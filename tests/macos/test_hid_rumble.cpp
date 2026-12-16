// Compile on macOS with clang++ -std=c++17 -framework IOKit -framework
// CoreFoundation. Exercise the real writer and frame construction, intercepting
// only IOKit output.
#define IOHIDDeviceSetReport capture_report
#include "../../src/platform/psx_macos_hid_rumble.cpp"
#undef IOHIDDeviceSetReport

#include <algorithm>
#include <array>
#include <cassert>
#include <vector>

namespace {
std::mutex captures_mu;
std::condition_variable captures_cv;
std::vector<std::array<uint8_t, 78>> captures;
unsigned stop_attempts = 0, successful_stops = 0;
} // namespace

IOReturn capture_report(IOHIDDeviceRef, IOHIDReportType type, CFIndex report_id,
                        const uint8_t *report, CFIndex report_length) {
  assert(type == kIOHIDReportTypeOutput && report_id == 0 &&
         report_length == 78);
  std::array<uint8_t, 78> frame;
  std::copy_n(report, report_length, frame.begin());
  {
    std::lock_guard<std::mutex> lock(captures_mu);
    captures.push_back(frame);
    if (!frame[6] && !frame[7]) {
      if (++stop_attempts <= 4)
        return kIOReturnNotResponding;
      ++successful_stops;
    }
    captures_cv.notify_all();
  }
  return kIOReturnSuccess;
}

int main(int argc, char **) {
  using namespace std::chrono_literals;
  if (argc > 1) {
    // A real retained CF object and unopened manager let the production
    // shutdown guard release its resources without touching any hardware.
    g_manager = IOHIDManagerCreate(kCFAllocatorDefault, kIOHIDOptionsTypeNone);
    assert(g_manager);
    g_dev = reinterpret_cast<IOHIDDeviceRef>(
        const_cast<void *>(CFRetain(CFSTR("fixture device"))));
    g_worker = std::thread(writer_loop);
    return 42;
  }
  // No real device handle is passed to IOKit: report output is intercepted.
  g_dev = reinterpret_cast<IOHIDDeviceRef>(1);
  g_worker = std::thread(writer_loop);
  psx_host_rumble_update(1, 255);
  bool stopped = false;
  {
    std::unique_lock<std::mutex> lock(captures_mu);
    stopped =
        captures_cv.wait_for(lock, 2s, [] { return successful_stops > 0; });
    assert(!captures.empty());
    const auto &active = captures.front();
    assert(active[0] == 0x11 && active[1] == 0xc0 && active[3] == 3);
    assert(active[6] == 1 && active[7] == 255);
    // Independent IEEE CRC32 reference, with the A2 output-report prefix.
    const uint8_t active_crc[] = {0x3c, 0x13, 0x5a, 0x1f};
    assert(std::equal(active.begin() + 74, active.end(), active_crc));
    if (stopped) {
      const uint8_t stop_crc[] = {0x1c, 0x4e, 0x2f, 0x8f};
      assert(std::equal(captures.back().begin() + 74, captures.back().end(),
                        stop_crc));
    }
  }
  {
    std::lock_guard<std::mutex> lock(g_mu);
    g_quit = true;
  }
  g_cv.notify_one();
  g_worker.join();
  g_dev = nullptr;
  if (!stopped) {
    fputs("writer never retried a failed batch of stop reports\n", stderr);
    return 1;
  }
  return 0;
}
