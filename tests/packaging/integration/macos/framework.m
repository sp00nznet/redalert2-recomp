#import <Cocoa/Cocoa.h>
#import <Metal/Metal.h>
int main(void) {
    @autoreleasepool {
        if (@available(macOS 99.0, *)) NSLog(@"Future OS");
        id<MTLDevice> device = MTLCreateSystemDefaultDevice();
        NSLog(@"%@ %@", [NSApplication sharedApplication], device);
    }
    return 0;
}
