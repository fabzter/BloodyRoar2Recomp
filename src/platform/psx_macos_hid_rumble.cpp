// macOS DualShock 4 rumble over Bluetooth, written directly to IOKit HID.
//
// WHY THIS EXISTS: SDL's HIDAPI PS4 driver passes the Bluetooth effects report
// id to IOHIDDeviceSetReport as a separate argument and strips it from the
// payload (hidapi's convention). The DS4-compatible pads used here accept every
// such write at the API level (IOReturn 0) and ignore it, so rumble never
// starts. The convention these pads DO obey -- verified variant by variant
// against the hardware, including that a frame with a zeroed CRC leaves the
// motor running -- is: report id 0 passed to IOHIDDeviceSetReport, with the
// report id byte (0x11) inside a 78-byte buffer:
//
//   frame[0]      = 0x11   Bluetooth effects report id
//   frame[1]      = 0xC0   HID output + CRC present
//   frame[3]      = 0x03   effect mask (rumble | led)
//   frame[6]      = small / high-frequency motor (0..255)
//   frame[7]      = large / low-frequency motor  (0..255)
//   frame[74..77] = CRC32 over the byte 0xA2 followed by frame[0..73]
//
// THREADING: IOHIDDeviceSetReport is a SYNCHRONOUS Bluetooth write and measured
// 5-20 ms per call (spikes to ~78 ms) on this hardware. Calling it from the
// frame loop cost 30-90 ms frames -- a visible FPS collapse. All writes now
// happen on a dedicated worker thread; the frame loop only publishes the
// latest motor values (a one-slot mailbox, so a slow link can never build a
// queue). The pad holds its effect until told otherwise. Start/stop are sent
// promptly; changing active values coalesce between keepalives. A watchdog
// stops the effect if the frame loop stops renewing it.
//
// Only a unique Bluetooth DS4 v1/v2 (Sony VID 0x054c, PID 0x05c4/0x09cc) can
// claim this backend. USB, ambiguous matches, and other pads stay on SDL.

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#if defined(__APPLE__)

#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/hid/IOHIDKeys.h>
#include <IOKit/hid/IOHIDManager.h>

#include <chrono>
#include <condition_variable>
#include <mutex>
#include <thread>

namespace {

using Clock = std::chrono::steady_clock;
constexpr auto kKeepalive = std::chrono::milliseconds(100);
constexpr auto kHold = std::chrono::milliseconds(250);

IOHIDDeviceRef g_dev = nullptr;
IOHIDManagerRef g_manager = nullptr;

/* --- one-slot mailbox between the frame loop and the writer thread ---------
 */
std::mutex g_mu;
std::condition_variable g_cv;
uint8_t g_req_small = 0;
uint8_t g_req_large = 0;
Clock::time_point g_expires{};
bool g_quit = false;
std::thread g_worker;

/* --- write-cost instrumentation (PSX_RUMBLE_TRACE=1) ---------------------- */
double now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (double)ts.tv_sec * 1000.0 + (double)ts.tv_nsec / 1e6;
}
bool trace_enabled(void) {
  static const bool on = [] {
    const char *e = getenv("PSX_RUMBLE_TRACE");
    return e && e[0] && e[0] != '0';
  }();
  return on;
}
double g_win_start = 0.0;
unsigned g_win_calls = 0;
double g_win_total_ms = 0.0;
double g_win_max_ms = 0.0;

void account_write(double ms) {
  if (!trace_enabled())
    return;
  const double t = now_ms();
  if (g_win_start == 0.0)
    g_win_start = t;
  g_win_calls++;
  g_win_total_ms += ms;
  if (ms > g_win_max_ms)
    g_win_max_ms = ms;
  if (t - g_win_start >= 1000.0) {
    fprintf(stdout,
            "psxrecomp hid-rumble: %u writes/s, avg %.2f ms, max %.2f ms "
            "(writer thread)\n",
            g_win_calls, g_win_total_ms / (double)g_win_calls, g_win_max_ms);
    fflush(stdout);
    g_win_start = t;
    g_win_calls = 0;
    g_win_total_ms = 0.0;
    g_win_max_ms = 0.0;
  }
}

uint32_t crc32_ieee(const uint8_t *data, size_t len) {
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < len; ++i) {
    crc ^= (uint32_t)data[i];
    for (int b = 0; b < 8; ++b)
      crc = (crc & 1u) ? ((crc >> 1) ^ 0xEDB88320u) : (crc >> 1);
  }
  return ~crc;
}

void build_frame(uint8_t small, uint8_t large, uint8_t out[78]) {
  memset(out, 0, 78);
  out[0] = 0x11;
  out[1] = 0xC0;
  out[3] = 0x03;
  out[6] = small;
  out[7] = large;
  uint8_t crc_input[75];
  crc_input[0] = 0xA2;
  memcpy(&crc_input[1], out, 74);
  const uint32_t crc = crc32_ieee(crc_input, sizeof(crc_input));
  out[74] = (uint8_t)(crc & 0xFFu);
  out[75] = (uint8_t)((crc >> 8) & 0xFFu);
  out[76] = (uint8_t)((crc >> 16) & 0xFFu);
  out[77] = (uint8_t)((crc >> 24) & 0xFFu);
}

bool write_frame(uint8_t small, uint8_t large) {
  if (!g_dev)
    return false;
  uint8_t buf[78];
  build_frame(small, large, buf);
  const double t0 = trace_enabled() ? now_ms() : 0.0;
  const IOReturn r = IOHIDDeviceSetReport(g_dev, kIOHIDReportTypeOutput,
                                          0 /* report id */, buf, sizeof(buf));
  if (trace_enabled())
    account_write(now_ms() - t0);
  return r == kIOReturnSuccess;
}

bool stop_effect() {
  // A Bluetooth frame may be dropped. All repetitions have a valid CRC.
  bool accepted = false;
  for (int i = 0; i < 4; ++i)
    accepted |= write_frame(0, 0);
  return accepted;
}

void writer_loop() {
  bool stop_pending = false;
  Clock::time_point next_send{}, next_stop{};
  std::unique_lock<std::mutex> lk(g_mu);
  for (;;) {
    if (g_quit) {
      lk.unlock();
      if (stop_pending)
        (void)stop_effect();
      return;
    }
    const auto now = Clock::now();
    const bool active = (g_req_small || g_req_large) && now < g_expires;
    if (active && (!stop_pending || now >= next_send)) {
      const uint8_t small = g_req_small, large = g_req_large;
      lk.unlock();
      (void)write_frame(small, large);
      next_send = Clock::now() + kKeepalive;
      stop_pending = true;
      next_stop = {};
      lk.lock();
    } else if (!active && stop_pending) {
      if (now < next_stop) {
        g_cv.wait_until(lk, next_stop);
        continue;
      }
      lk.unlock();
      stop_pending = !stop_effect();
      next_stop = Clock::now() + kKeepalive;
      lk.lock();
    } else if (active) {
      g_cv.wait_until(lk, g_expires < next_send ? g_expires : next_send);
    } else {
      g_cv.wait(lk);
    }
  }
}

bool ds4_family(uint16_t vid, uint16_t pid) {
  /* DualShock 4 v1/v2 only. DualSense uses a different frame layout and is
   * deliberately left on SDL's path. */
  return vid == 0x054C && (pid == 0x05C4 || pid == 0x09CC);
}

bool bluetooth_device(IOHIDDeviceRef device) {
  CFTypeRef transport =
      IOHIDDeviceGetProperty(device, CFSTR(kIOHIDTransportKey));
  return transport && CFGetTypeID(transport) == CFStringGetTypeID() &&
         CFEqual(transport, CFSTR("Bluetooth"));
}

} // namespace

extern "C" {

int psx_host_rumble_attach(uint16_t vid, uint16_t pid) {
  if (!ds4_family(vid, pid) || g_dev)
    return 0;

  IOHIDManagerRef mgr =
      IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
  if (!mgr)
    return 0;

  int vid_i = (int)vid, pid_i = (int)pid;
  CFNumberRef vid_n =
      CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &vid_i);
  CFNumberRef pid_n =
      CFNumberCreate(kCFAllocatorDefault, kCFNumberIntType, &pid_i);
  const void *keys[] = {CFSTR(kIOHIDVendorIDKey), CFSTR(kIOHIDProductIDKey)};
  const void *vals[] = {vid_n, pid_n};
  CFDictionaryRef match =
      vid_n && pid_n ? CFDictionaryCreate(kCFAllocatorDefault, keys, vals, 2,
                                          &kCFTypeDictionaryKeyCallBacks,
                                          &kCFTypeDictionaryValueCallBacks)
                     : nullptr;
  if (vid_n)
    CFRelease(vid_n);
  if (pid_n)
    CFRelease(pid_n);
  if (!match) {
    CFRelease(mgr);
    return 0;
  }
  IOHIDManagerSetDeviceMatching(mgr, match);
  CFRelease(match);
  if (IOHIDManagerOpen(mgr, kIOHIDOptionsTypeNone) != kIOReturnSuccess) {
    CFRelease(mgr);
    return 0;
  }

  CFSetRef devices = IOHIDManagerCopyDevices(mgr);
  if (devices) {
    if (CFSetGetCount(devices) == 1) {
      const void *entry = nullptr;
      CFSetGetValues(devices, &entry);
      auto dev = reinterpret_cast<IOHIDDeviceRef>(const_cast<void *>(entry));
      if (dev && bluetooth_device(dev)) {
        CFRetain(dev);
        g_dev = dev;
      }
    }
    CFRelease(devices);
  }
  if (!g_dev) {
    IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone);
    CFRelease(mgr);
    return 0;
  }

  {
    std::lock_guard<std::mutex> lk(g_mu);
    g_quit = false;
    g_req_small = g_req_large = 0;
    g_expires = {};
  }
  try {
    g_worker = std::thread(writer_loop);
  } catch (const std::system_error &) {
    IOHIDManagerClose(mgr, kIOHIDOptionsTypeNone);
    CFRelease(mgr);
    CFRelease(g_dev);
    g_dev = nullptr;
    return 0;
  }
  g_manager = mgr;
  return 1;
}

/* Called from the frame loop: publish the latest motor values. Never blocks on
 * the device -- the writer thread owns every HID write. */
void psx_host_rumble_update(uint8_t small, uint8_t large) {
  if (!g_dev)
    return;
  {
    std::lock_guard<std::mutex> lk(g_mu);
    g_req_small = small;
    g_req_large = large;
    g_expires = Clock::now() + kHold;
  }
  g_cv.notify_one();
}

void psx_host_rumble_detach(void) {
  if (!g_dev)
    return;
  {
    std::lock_guard<std::mutex> lk(g_mu);
    g_quit = true;
  }
  g_cv.notify_one();
  if (g_worker.joinable())
    g_worker.join();
  IOHIDManagerClose(g_manager, kIOHIDOptionsTypeNone);
  CFRelease(g_manager);
  CFRelease(g_dev);
  g_manager = nullptr;
  g_dev = nullptr;
}

} // extern "C"

namespace {
// Constructed after the mailbox and worker. On a normal early process return
// (e.g. window creation fails after opening the controller), join before the
// worker or its synchronization primitives begin static destruction.
struct Shutdown {
  ~Shutdown() { psx_host_rumble_detach(); }
} shutdown;
} // namespace

#else /* !__APPLE__ */

extern "C" {
int psx_host_rumble_attach(uint16_t vid, uint16_t pid) {
  (void)vid;
  (void)pid;
  return 0;
}
void psx_host_rumble_update(uint8_t small, uint8_t large) {
  (void)small;
  (void)large;
}
void psx_host_rumble_detach(void) {}
}

#endif /* __APPLE__ */