// A tiny stand-in for adb / fastboot / hdc used to test the xdb wrapper.
// It just echoes the exact argv it received, so you can verify how the
// prefix and forwarded args arrive at the real tool.
//
// Build one binary per tool name; argv[0] identifies which tool it poses as:
//   g++ -std=c++17 -o libs/adb       mock_tool.cc
//   g++ -std=c++17 -o libs/fastboot  mock_tool.cc
//   g++ -std=c++17 -o libs/hdc       mock_tool.cc
#include <cstdio>
#include <string>

int main(int argc, char *argv[]) {
    const char *name = (argc > 0 && argv[0]) ? argv[0] : "(null)";

    // Print the invocation name first (useful when several tools share one
    // binary), then each argument on its own numbered line.
    std::printf("MOCK %s: argc=%d\n", name, argc);
    for (int i = 0; i < argc; ++i) {
        std::printf("  argv[%d] = \"%s\"\n", i, argv[i] ? argv[i] : "(null)");
    }
    return 0;
}
