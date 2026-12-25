/*
 * iPadStreamDeck — Ultra-Optimized 60 FPS Native UIKit App for iPad 1 (iOS 5.1.1, armv7)
 * - Persistent pre-built OpenDeck & Monitoring views (instant 0ms tab switching, zero allocs)
 * - Floating flat iOS 27-style bottom pill slider (tap or swipe, pure CoreAnimation)
 * - Background PNG decoding & opaque views tuned for Apple A4 / PowerVR SGX535 GPU
 * - Connects directly over USB 2.0 via usbmuxd (TCP port 8766, <1ms latency)
 */

#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <AudioToolbox/AudioToolbox.h>
#include <arpa/inet.h>
#include <dlfcn.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define USB_LISTEN_PORT 8766

// PC -> iPad frame types
#define MSG_CONFIG    0x01
#define MSG_WIDGETS   0x02
#define MSG_OD_IMG    0x03
#define MSG_OD_CLEAR  0x04
#define MSG_ASSET_IMG        0x05
#define MSG_ARTWORK          0x06
#define MSG_CONFIRM_SHUTDOWN 0x07
#define MSG_TERM_OUT         0x08
#define MSG_AUDIO_PCM        0x09
#define MSG_OD_IMG_REF       0x0A
#define MSG_CIDER_QUEUE      0x0B
#define MSG_OPEN_OVERLAY     0x0C
#define MSG_OD_BATCH         0x0D
#define MSG_MON_DETAIL       0x0E
#define MSG_AGY_SESSIONS     0x0F
#define MSG_SCREEN_FRAME     0x30
#define OD_IMG_CACHE_MAX     160

static uint64_t fnv1a_64(const uint8_t *data, uint32_t len) {
    uint64_t h = 0xCBF29CE484222325ULL;
    for (uint32_t i = 0; i < len; i++) {
        h ^= (uint64_t)data[i];
        h *= 0x100000001B3ULL;
    }
    return h;
}

// iPad -> PC frame types
#define MSG_OD_KEY_DOWN      0x10
#define MSG_OD_KEY_UP        0x11
#define MSG_TRIGGER          0x12
#define MSG_VOLUME           0x13
#define MSG_PING             0x14
#define MSG_MONITOR          0x15
#define MSG_AUDIO_SINK       0x16
#define MSG_APP_VOL          0x17
#define MSG_DISCORD_VOL      0x18
#define MSG_VOLUME_SET       0x19
#define MSG_MEDIA_CMD        0x1A
#define MSG_SHUTDOWN_CONFIRM 0x1B
#define MSG_TERM_IN          0x1C
#define MSG_CLIPBOARD_SELECT 0x1D
#define MSG_CIDER_JUMP       0x1E
#define MSG_OD_NEED_IMG      0x1F
#define MSG_OD_HAVE_HASHES   0x20
#define MSG_HAVE_ASSETS      0x21
#define MSG_ACTIVE_TAB       0x22
#define MSG_SMARTHOME_CMD    0x23
#define MSG_MON_SELECT       0x24
#define MSG_KILL_PROC        0x25
#define MSG_AGY_SELECT       0x26
#define MSG_AGY_SEND         0x27
#define MSG_AGY_ACTION       0x28
#define MSG_SCREEN_CTRL      0x29
#define MSG_SCREEN_TOUCH     0x2A
#define MSG_SCREEN_KEY       0x2B

static UIColor *colorFromHex(NSString *hex, UIColor *fallback) {
    if (![hex isKindOfClass:[NSString class]] || [hex length] < 4) return fallback;
    NSString *s = [hex hasPrefix:@"#"] ? [hex substringFromIndex:1] : hex;
    if ([s length] != 6) return fallback;
    unsigned int rgb = 0;
    NSScanner *sc = [NSScanner scannerWithString:s];
    if (![sc scanHexInt:&rgb]) return fallback;
    return [UIColor colorWithRed:((rgb >> 16) & 0xFF) / 255.0f
                           green:((rgb >> 8) & 0xFF) / 255.0f
                            blue:(rgb & 0xFF) / 255.0f
                           alpha:1.0f];
}

// 100% thread-safe pure CoreGraphics rounded-corner pre-decoder (safe on iOS 5.1.1 background threads!)
static UIImage *makeRoundedKeyImage(UIImage *src, CGFloat size, CGFloat radius) {
    if (!src || size <= 0.0f) return nil;
    CGImageRef cgImg = [src CGImage];
    if (!cgImg) return src;
    size_t dim = (size_t)ceilf(size);
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(NULL, dim, dim, 8, dim * 4, cs,
                                             kCGImageAlphaNoneSkipFirst | kCGBitmapByteOrder32Little);
    CGColorSpaceRelease(cs);
    if (!ctx) return src;

    CGFloat w = (CGFloat)dim;
    CGFloat h = (CGFloat)dim;
    // Fill opaque dark bezel background so the resulting UIImage needs NO alpha blending!
    CGContextSetRGBFillColor(ctx, 0.043f, 0.051f, 0.071f, 1.0f);
    CGContextFillRect(ctx, CGRectMake(0, 0, w, h));

    // Rounded rectangle clip path in pure CoreGraphics
    CGFloat r = radius;
    CGContextBeginPath(ctx);
    CGContextMoveToPoint(ctx, r, 0);
    CGContextAddArcToPoint(ctx, w, 0, w, r, r);
    CGContextAddArcToPoint(ctx, w, h, w - r, h, r);
    CGContextAddArcToPoint(ctx, 0, h, 0, h - r, r);
    CGContextAddArcToPoint(ctx, 0, 0, r, 0, r);
    CGContextClosePath(ctx);
    CGContextClip(ctx);

    CGContextSetInterpolationQuality(ctx, kCGInterpolationLow);
    CGContextDrawImage(ctx, CGRectMake(0, 0, w, h), cgImg);

    CGImageRef outCG = CGBitmapContextCreateImage(ctx);
    CGContextRelease(ctx);
    if (!outCG) return src;
    UIImage *out = [UIImage imageWithCGImage:outCG];
    CGImageRelease(outCG);
    return out ? out : src;
}

// ---------------------------------------------------------------------------
// Ultra-low-latency iOS 5.1.1 AudioQueue PCM Player (44.1 kHz, 16-bit Stereo)
// Pull-model ring buffer: never starves AudioQueue on Wi-Fi jitter, never
// deadlocks on mutexes, auto-sleeps when idle, and fully recreates the queue
// if CoreAudio stalls after sleep/wake or iOS audio interruptions.
// ---------------------------------------------------------------------------
#define AQ_NUM_BUFS     4
#define AQ_BUF_SIZE     4096
#define AQ_RING_SIZE    65536
#define AQ_RING_MASK    (AQ_RING_SIZE - 1)
#define AQ_PREBUF_BYTES 12288
#define AQ_MAX_BACKLOG  32768

static AudioQueueRef gAudioQueue = NULL;
static AudioQueueBufferRef gAudioBufs[AQ_NUM_BUFS];
static BOOL gAudioSessionInited = NO;
static volatile BOOL gAudioRunning = NO;
static volatile double gAudioLastCbTime = 0.0;
static volatile double gAudioLastPushTime = 0.0;

static uint8_t gAudioRing[AQ_RING_SIZE];
static uint32_t gRingRead = 0;
static uint32_t gRingWrite = 0;
static uint32_t gRingCount = 0;

static pthread_mutex_t gRingMutex = PTHREAD_MUTEX_INITIALIZER;
static pthread_mutex_t gAqCtrlMutex = PTHREAD_MUTEX_INITIALIZER;

static void aqCopy32(uint8_t *dst, const uint8_t *src, uint32_t len) {
    uint32_t words = len >> 2;
    uint32_t *d = (uint32_t *)dst;
    const uint32_t *s = (const uint32_t *)src;
    for (uint32_t i = 0; i < words; i++) {
        d[i] = s[i];
        asm volatile("" ::: "memory");
    }
}

static void aqZero32(uint8_t *dst, uint32_t len) {
    uint32_t words = len >> 2;
    uint32_t *d = (uint32_t *)dst;
    for (uint32_t i = 0; i < words; i++) {
        d[i] = 0;
        asm volatile("" ::: "memory");
    }
}

static void aqReadRing(uint8_t *dst, uint32_t len) {
    uint32_t got = 0;
    pthread_mutex_lock(&gRingMutex);
    uint32_t avail = gRingCount;
    if (avail > len) avail = len;
    avail &= ~3U; // 4-byte 16-bit stereo sample alignment
    if (avail > 0) {
        uint32_t first = AQ_RING_SIZE - gRingRead;
        if (first > avail) first = avail;
        aqCopy32(dst, gAudioRing + gRingRead, first);
        if (avail > first) {
            aqCopy32(dst + first, gAudioRing, avail - first);
        }
        gRingRead = (gRingRead + avail) & AQ_RING_MASK;
        gRingCount -= avail;
        got = avail;
    }
    pthread_mutex_unlock(&gRingMutex);
    if (got < len) {
        aqZero32(dst + got, len - got);
    }
}

static void aqDestroyQueueLocked(void) {
    gAudioRunning = NO;
    AudioQueueRef q = gAudioQueue;
    gAudioQueue = NULL;
    for (int i = 0; i < AQ_NUM_BUFS; i++) gAudioBufs[i] = NULL;
    if (q) {
        AudioQueueStop(q, true);
        AudioQueueDispose(q, true);
    }
}

static void aqInterruptionListener(void *inClientData, UInt32 inInterruptionState) {
    pthread_mutex_lock(&gAqCtrlMutex);
    if (inInterruptionState == kAudioSessionBeginInterruption) {
        gAudioRunning = NO;
        if (gAudioQueue) AudioQueuePause(gAudioQueue);
    } else if (inInterruptionState == kAudioSessionEndInterruption) {
        // Destroy stale queue so next incoming PCM frame cleanly recreates & primes it
        aqDestroyQueueLocked();
        AudioSessionSetActive(true);
    }
    pthread_mutex_unlock(&gAqCtrlMutex);
}

static void aqOutputCallback(void *inUserData, AudioQueueRef inAQ, AudioQueueBufferRef inBuffer) {
    double now = CFAbsoluteTimeGetCurrent();
    gAudioLastCbTime = now;
    if (!gAudioRunning || inAQ != gAudioQueue) {
        return;
    }
    // Auto-idle after 3s without packets from PC (saves CPU when switching sinks)
    if (gAudioLastPushTime > 0.0 && (now - gAudioLastPushTime) > 3.0) {
        gAudioRunning = NO;
        return;
    }
    aqReadRing((uint8_t *)inBuffer->mAudioData, AQ_BUF_SIZE);
    inBuffer->mAudioDataByteSize = AQ_BUF_SIZE;
    if (AudioQueueEnqueueBuffer(inAQ, inBuffer, 0, NULL) != noErr) {
        gAudioRunning = NO;
    }
}

static void aqStartQueueLocked(double now) {
    aqDestroyQueueLocked();

    if (!gAudioSessionInited) {
        AudioSessionInitialize(CFRunLoopGetMain(), kCFRunLoopCommonModes, aqInterruptionListener, NULL);
        gAudioSessionInited = YES;
    }
    UInt32 cat = kAudioSessionCategory_MediaPlayback;
    AudioSessionSetProperty(kAudioSessionProperty_AudioCategory, sizeof(cat), &cat);
    AudioSessionSetActive(true);

    AudioStreamBasicDescription fmt;
    memset(&fmt, 0, sizeof(fmt));
    fmt.mSampleRate = 44100.0;
    fmt.mFormatID = kAudioFormatLinearPCM;
    fmt.mFormatFlags = kLinearPCMFormatFlagIsSignedInteger | kLinearPCMFormatFlagIsPacked;
    fmt.mBitsPerChannel = 16;
    fmt.mChannelsPerFrame = 2;
    fmt.mBytesPerFrame = 4;
    fmt.mFramesPerPacket = 1;
    fmt.mBytesPerPacket = 4;

    AudioQueueRef q = NULL;
    if (AudioQueueNewOutput(&fmt, aqOutputCallback, NULL, NULL, NULL, 0, &q) != noErr || !q) {
        return;
    }
    gAudioQueue = q;
    AudioQueueSetParameter(q, kAudioQueueParam_Volume, 1.0f);

    for (int i = 0; i < AQ_NUM_BUFS; i++) {
        if (AudioQueueAllocateBuffer(q, AQ_BUF_SIZE, &gAudioBufs[i]) != noErr || !gAudioBufs[i]) {
            aqDestroyQueueLocked();
            return;
        }
        aqReadRing((uint8_t *)gAudioBufs[i]->mAudioData, AQ_BUF_SIZE);
        gAudioBufs[i]->mAudioDataByteSize = AQ_BUF_SIZE;
        if (AudioQueueEnqueueBuffer(q, gAudioBufs[i], 0, NULL) != noErr) {
            aqDestroyQueueLocked();
            return;
        }
    }

    gAudioLastCbTime = now;
    gAudioRunning = YES;
    if (AudioQueueStart(q, NULL) != noErr) {
        aqDestroyQueueLocked();
    }
}

static void aqPushPCM(const void *data, uint32_t len) {
    if (!data || len < 4) return;
    len &= ~3U;
    if (len > AQ_MAX_BACKLOG) {
        data = (const uint8_t *)data + (len - AQ_MAX_BACKLOG);
        len = AQ_MAX_BACKLOG;
    }

    uint32_t buffered = 0;
    pthread_mutex_lock(&gRingMutex);
    // Keep latency bounded without abrupt audio jumps/clicks
    if (gRingCount + len > AQ_MAX_BACKLOG) {
        uint32_t drop = (gRingCount + len) - AQ_MAX_BACKLOG;
        drop = (drop + 3U) & ~3U;
        if (drop >= gRingCount) {
            gRingRead = gRingWrite;
            gRingCount = 0;
        } else {
            gRingRead = (gRingRead + drop) & AQ_RING_MASK;
            gRingCount -= drop;
        }
    }
    uint32_t first = AQ_RING_SIZE - gRingWrite;
    if (first > len) first = len;
    aqCopy32(gAudioRing + gRingWrite, (const uint8_t *)data, first);
    if (len > first) {
        aqCopy32(gAudioRing, (const uint8_t *)data + first, len - first);
    }
    gRingWrite = (gRingWrite + len) & AQ_RING_MASK;
    gRingCount += len;
    buffered = gRingCount;
    pthread_mutex_unlock(&gRingMutex);

    double now = CFAbsoluteTimeGetCurrent();
    gAudioLastPushTime = now;

    // Fast path: already running and callback is alive
    if (gAudioRunning && (now - gAudioLastCbTime) <= 1.5) {
        return;
    }

    pthread_mutex_lock(&gAqCtrlMutex);
    if (gAudioRunning && (now - gAudioLastCbTime) > 1.5) {
        // Watchdog: CoreAudio stalled (e.g. mediaserverd reset / sleep-wake) -> full recreate!
        aqStartQueueLocked(now);
    } else if (!gAudioRunning && buffered >= AQ_PREBUF_BYTES) {
        aqStartQueueLocked(now);
    }
    pthread_mutex_unlock(&gAqCtrlMutex);
}

// ---------------------------------------------------------------------------
// Ultra-fast 60 FPS CoreGraphics ANSI-Color Terminal Canvas (no WebKit lag!)
// Renders lines with embedded \x1b<RRGGBB> color tags directly on iOS 5.1.1!
// ---------------------------------------------------------------------------
@interface TerminalCanvasView : UIView {
    NSArray *_lines;
    UIFont *_font;
    CGFloat _lineH;
    UIColor *_defaultColor;
}
- (id)initWithFrame:(CGRect)frame font:(UIFont *)font bgColor:(UIColor *)bg;
- (CGFloat)setEncodedText:(NSString *)text minHeight:(CGFloat)minH;
@end

@implementation TerminalCanvasView

- (id)initWithFrame:(CGRect)frame font:(UIFont *)font bgColor:(UIColor *)bg {
    self = [super initWithFrame:frame];
    if (self) {
        self.backgroundColor = bg;
        self.opaque = YES;
        self.userInteractionEnabled = NO;
        _font = [font retain];
        _lineH = 15.5f;
        _defaultColor = [[UIColor colorWithRed:0.902f green:0.929f blue:0.953f alpha:1.0f] retain];
        _lines = [[NSArray alloc] init];
    }
    return self;
}

- (void)dealloc {
    [_lines release];
    [_font release];
    [_defaultColor release];
    [super dealloc];
}

- (CGFloat)setEncodedText:(NSString *)text minHeight:(CGFloat)minH {
    [_lines release];
    _lines = [[text componentsSeparatedByString:@"\n"] retain];
    CGFloat needed = 12.0f + [_lines count] * _lineH + 12.0f;
    CGFloat h = MAX(minH, needed);
    if (fabsf(self.frame.size.height - h) > 0.5f) {
        CGRect f = self.frame;
        f.size.height = h;
        self.frame = f;
    }
    [self setNeedsDisplay];
    return h;
}

static inline int hexNibble(unichar c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    return 0;
}

- (void)drawRect:(CGRect)rect {
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    if (!ctx) return;
    [self.backgroundColor setFill];
    CGContextFillRect(ctx, rect);

    NSInteger total = (NSInteger)[_lines count];
    if (total == 0) return;

    NSInteger firstRow = MAX(0, (NSInteger)floorf((rect.origin.y - 8.0f) / _lineH));
    NSInteger lastRow = MIN(total - 1, (NSInteger)ceilf((rect.origin.y + rect.size.height) / _lineH));

    for (NSInteger r = firstRow; r <= lastRow; r++) {
        NSString *line = [_lines objectAtIndex:r];
        NSUInteger len = [line length];
        if (len == 0) continue;
        CGFloat y = 4.0f + r * _lineH;
        CGFloat x = 2.0f;
        UIColor *curCol = _defaultColor;
        NSUInteger pos = 0;

        while (pos < len) {
            NSRange esc = [line rangeOfString:@"\x1b" options:0 range:NSMakeRange(pos, len - pos)];
            NSUInteger segEnd = (esc.location == NSNotFound) ? len : esc.location;
            if (segEnd > pos) {
                NSString *seg = [line substringWithRange:NSMakeRange(pos, segEnd - pos)];
                [curCol setFill];
                CGSize sz = [seg drawAtPoint:CGPointMake(x, y) withFont:_font];
                x += sz.width;
            }
            if (esc.location == NSNotFound) break;
            if (esc.location + 7 <= len) {
                int r8 = (hexNibble([line characterAtIndex:esc.location + 1]) << 4) | hexNibble([line characterAtIndex:esc.location + 2]);
                int g8 = (hexNibble([line characterAtIndex:esc.location + 3]) << 4) | hexNibble([line characterAtIndex:esc.location + 4]);
                int b8 = (hexNibble([line characterAtIndex:esc.location + 5]) << 4) | hexNibble([line characterAtIndex:esc.location + 6]);
                curCol = [UIColor colorWithRed:r8 / 255.0f green:g8 / 255.0f blue:b8 / 255.0f alpha:1.0f];
                pos = esc.location + 7;
            } else {
                break;
            }
        }
    }
}

@end

// ---------------------------------------------------------------------------
// Ultra-lightweight CoreGraphics Live Sparkline Graph (30 samples, 0 allocs)
// ---------------------------------------------------------------------------
#define SPARK_MAX 30

@interface SparklineView : UIView {
    float _vals[SPARK_MAX];
    int _count;
    UIColor *_lineColor;
    UIColor *_fillColor;
}
- (id)initWithFrame:(CGRect)frame color:(UIColor *)color bgColor:(UIColor *)bg;
- (void)pushValue:(float)pct;
- (void)setLineColor:(UIColor *)color;
- (void)copyHistoryFrom:(SparklineView *)other;
@end

@implementation SparklineView

- (id)initWithFrame:(CGRect)frame color:(UIColor *)color bgColor:(UIColor *)bg {
    self = [super initWithFrame:frame];
    if (self) {
        self.backgroundColor = bg;
        self.opaque = YES;
        self.userInteractionEnabled = NO;
        _lineColor = [color retain];
        CGFloat r = 0.2f, g = 0.5f, b = 1.0f, a = 1.0f;
        if ([color respondsToSelector:@selector(getRed:green:blue:alpha:)]) {
            [color getRed:&r green:&g blue:&b alpha:&a];
        }
        _fillColor = [[UIColor colorWithRed:r green:g blue:b alpha:0.22f] retain];
        _count = 0;
    }
    return self;
}

- (void)dealloc {
    [_lineColor release];
    [_fillColor release];
    [super dealloc];
}

- (void)setLineColor:(UIColor *)color {
    if (!color) return;
    [_lineColor release];
    _lineColor = [color retain];
    CGFloat r = 0.2f, g = 0.5f, b = 1.0f, a = 1.0f;
    if ([color respondsToSelector:@selector(getRed:green:blue:alpha:)]) {
        [color getRed:&r green:&g blue:&b alpha:&a];
    }
    [_fillColor release];
    _fillColor = [[UIColor colorWithRed:r green:g blue:b alpha:0.22f] retain];
    [self setNeedsDisplay];
}

- (void)copyHistoryFrom:(SparklineView *)other {
    if (!other) {
        _count = 0;
        [self setNeedsDisplay];
        return;
    }
    _count = other->_count;
    for (int i = 0; i < SPARK_MAX; i++) {
        _vals[i] = other->_vals[i];
    }
    [self setNeedsDisplay];
}

- (void)pushValue:(float)pct {
    if (pct < 0.0f) pct = 0.0f;
    if (pct > 100.0f) pct = 100.0f;
    if (_count < SPARK_MAX) {
        _vals[_count++] = pct;
    } else {
        for (int i = 1; i < SPARK_MAX; i++) _vals[i - 1] = _vals[i];
        _vals[SPARK_MAX - 1] = pct;
    }
    // Skip CoreGraphics redraw while Monitoring tab is hidden (saves A4/SGX535 GPU!)
    if (!self.hidden && self.window && self.superview && !self.superview.hidden &&
        (!self.superview.superview || !self.superview.superview.hidden)) {
        [self setNeedsDisplay];
    }
}

- (void)drawRect:(CGRect)rect {
    CGContextRef ctx = UIGraphicsGetCurrentContext();
    if (!ctx) return;
    [self.backgroundColor setFill];
    CGContextFillRect(ctx, rect);

    if (_count < 2) return;

    CGFloat w = rect.size.width;
    CGFloat h = rect.size.height;
    CGFloat padTop = 4.0f;
    CGFloat drawH = h - padTop - 2.0f;
    CGFloat stepX = w / (CGFloat)(SPARK_MAX - 1);
    CGFloat startX = w - (CGFloat)(_count - 1) * stepX;

    // Subtle horizontal 50% guide line
    CGContextSetRGBStrokeColor(ctx, 1.0f, 1.0f, 1.0f, 0.08f);
    CGContextSetLineWidth(ctx, 1.0f);
    CGContextMoveToPoint(ctx, 0, padTop + drawH * 0.5f);
    CGContextAddLineToPoint(ctx, w, padTop + drawH * 0.5f);
    CGContextStrokePath(ctx);

    // Filled area under curve
    CGContextBeginPath(ctx);
    CGContextMoveToPoint(ctx, startX, h);
    for (int i = 0; i < _count; i++) {
        CGFloat x = startX + i * stepX;
        CGFloat y = padTop + drawH * (1.0f - _vals[i] / 100.0f);
        CGContextAddLineToPoint(ctx, x, y);
    }
    CGContextAddLineToPoint(ctx, w, h);
    CGContextClosePath(ctx);
    [_fillColor setFill];
    CGContextFillPath(ctx);

    // Crisp 2px stroke line
    CGContextBeginPath(ctx);
    for (int i = 0; i < _count; i++) {
        CGFloat x = startX + i * stepX;
        CGFloat y = padTop + drawH * (1.0f - _vals[i] / 100.0f);
        if (i == 0) CGContextMoveToPoint(ctx, x, y);
        else CGContextAddLineToPoint(ctx, x, y);
    }
    [_lineColor setStroke];
    CGContextSetLineWidth(ctx, 2.0f);
    CGContextSetLineJoin(ctx, kCGLineJoinRound);
    CGContextSetLineCap(ctx, kCGLineCapRound);
    CGContextStrokePath(ctx);
}

@end

static float parseWidgetPercent(NSString *val) {
    if (![val isKindOfClass:[NSString class]] || [val length] == 0) return -1.0f;
    NSRange slash = [val rangeOfString:@"/"];
    if (slash.location != NSNotFound) {
        float used = [[val substringToIndex:slash.location] floatValue];
        float total = [[val substringFromIndex:slash.location + 1] floatValue];
        if (total > 0.0f) return (used / total) * 100.0f;
        return -1.0f;
    }
    if ([val rangeOfString:@"°"].location != NSNotFound || [val rangeOfString:@"C"].location != NSNotFound) {
        return [val floatValue];
    }
    if ([val rangeOfString:@"%"].location != NSNotFound) {
        return [val floatValue];
    }
    return -1.0f;
}

// ---------------------------------------------------------------------------
// Main ViewController
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// 60 FPS Pre-Rendered HSV Color Wheel (Apple A4 friendly, zero per-frame pixel loop)
// ---------------------------------------------------------------------------
static UIImage *gCachedColorWheelImg = nil;

static UIImage *sharedColorWheelImage(int dim) {
    if (gCachedColorWheelImg) return gCachedColorWheelImg;
    size_t rowBytes = (size_t)dim * 4;
    uint8_t *px = (uint8_t *)calloc((size_t)dim * (size_t)dim, 4);
    if (!px) return nil;
    float cx = (dim - 1) * 0.5f;
    float cy = (dim - 1) * 0.5f;
    float rad = dim * 0.5f - 1.5f;
    for (int y = 0; y < dim; y++) {
        float dy = (float)y - cy;
        for (int x = 0; x < dim; x++) {
            float dx = (float)x - cx;
            float dist = sqrtf(dx * dx + dy * dy);
            uint8_t *p = px + (size_t)y * rowBytes + (size_t)x * 4;
            if (dist > rad + 1.0f) {
                p[0] = 27; p[1] = 32; p[2] = 45; p[3] = 255; // opaque rowBg
                continue;
            }
            float sat = dist / rad;
            if (sat > 1.0f) sat = 1.0f;
            float ang = atan2f(dy, dx);
            if (ang < 0.0f) ang += 6.2831853f;
            float h6 = (ang / 6.2831853f) * 6.0f;
            int sector = (int)h6;
            float f = h6 - (float)sector;
            float q = 1.0f - sat * f;
            float t = 1.0f - sat * (1.0f - f);
            float m = 1.0f - sat;
            float r = 1.0f, g = 1.0f, b = 1.0f;
            switch (sector % 6) {
                case 0: r = 1.0f; g = t; b = m; break;
                case 1: r = q; g = 1.0f; b = m; break;
                case 2: r = m; g = 1.0f; b = t; break;
                case 3: r = m; g = q; b = 1.0f; break;
                case 4: r = t; g = m; b = 1.0f; break;
                default: r = 1.0f; g = m; b = q; break;
            }
            if (dist > rad) {
                float a = 1.0f - (dist - rad);
                if (a < 0.0f) a = 0.0f;
                r = r * a + (27.0f / 255.0f) * (1.0f - a);
                g = g * a + (32.0f / 255.0f) * (1.0f - a);
                b = b * a + (45.0f / 255.0f) * (1.0f - a);
            }
            p[0] = (uint8_t)(r * 255.0f + 0.5f);
            p[1] = (uint8_t)(g * 255.0f + 0.5f);
            p[2] = (uint8_t)(b * 255.0f + 0.5f);
            p[3] = 255;
        }
    }
    CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx = CGBitmapContextCreate(px, dim, dim, 8, rowBytes, cs, kCGImageAlphaPremultipliedLast);
    CGImageRef cg = CGBitmapContextCreateImage(ctx);
    gCachedColorWheelImg = [[UIImage imageWithCGImage:cg] retain];
    CGImageRelease(cg);
    CGContextRelease(ctx);
    CGColorSpaceRelease(cs);
    free(px);
    return gCachedColorWheelImg;
}

@interface ColorWheelView : UIView {
    UIImageView *_wheelIV;
    UIView *_thumb;
    NSString *_deviceId;
    UIView *_swatchView;
    UILabel *_hexLabel;
    UIScrollView *_parentScroll;
    id _target;
    SEL _action;
    NSString *_selectedHex;
}
@property (nonatomic, copy) NSString *deviceId;
@property (nonatomic, assign) UIView *swatchView;
@property (nonatomic, assign) UILabel *hexLabel;
@property (nonatomic, assign) UIScrollView *parentScroll;
@property (nonatomic, assign) id target;
@property (nonatomic, assign) SEL action;
@property (nonatomic, readonly) NSString *selectedHex;
@end

@implementation ColorWheelView
@synthesize deviceId = _deviceId, swatchView = _swatchView, hexLabel = _hexLabel, parentScroll = _parentScroll, target = _target, action = _action, selectedHex = _selectedHex;

- (id)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.opaque = YES;
        self.backgroundColor = [UIColor colorWithRed:0.105f green:0.125f blue:0.175f alpha:1.0f];
        _selectedHex = [@"#4FC3F7" retain];
        _wheelIV = [[UIImageView alloc] initWithFrame:self.bounds];
        _wheelIV.image = sharedColorWheelImage(160);
        _wheelIV.opaque = YES;
        [self addSubview:_wheelIV];
        [_wheelIV release];

        _thumb = [[UIView alloc] initWithFrame:CGRectMake(frame.size.width * 0.5f - 9.0f, frame.size.height * 0.5f - 9.0f, 18.0f, 18.0f)];
        _thumb.backgroundColor = [UIColor colorWithRed:0.31f green:0.76f blue:0.97f alpha:1.0f];
        _thumb.layer.cornerRadius = 9.0f;
        _thumb.layer.borderWidth = 2.5f;
        _thumb.layer.borderColor = [UIColor whiteColor].CGColor;
        _thumb.userInteractionEnabled = NO;
        [self addSubview:_thumb];
        [_thumb release];
    }
    return self;
}

- (void)dealloc {
    [_deviceId release];
    [_selectedHex release];
    [super dealloc];
}

- (void)pickAtPoint:(CGPoint)pt {
    CGFloat cx = self.bounds.size.width * 0.5f;
    CGFloat cy = self.bounds.size.height * 0.5f;
    CGFloat rad = MIN(cx, cy) - 3.0f;
    CGFloat dx = pt.x - cx;
    CGFloat dy = pt.y - cy;
    CGFloat dist = sqrtf((float)(dx * dx + dy * dy));
    if (dist > rad && dist > 0.001f) {
        dx = dx * (rad / dist);
        dy = dy * (rad / dist);
        dist = rad;
    }
    _thumb.center = CGPointMake(cx + dx, cy + dy);

    float sat = (rad > 0.0f) ? (float)(dist / rad) : 0.0f;
    if (sat > 1.0f) sat = 1.0f;
    float ang = atan2f((float)dy, (float)dx);
    if (ang < 0.0f) ang += 6.2831853f;
    float h6 = (ang / 6.2831853f) * 6.0f;
    int sector = (int)h6;
    float f = h6 - (float)sector;
    float q = 1.0f - sat * f;
    float t = 1.0f - sat * (1.0f - f);
    float m = 1.0f - sat;
    float r = 1.0f, g = 1.0f, b = 1.0f;
    switch (sector % 6) {
        case 0: r = 1.0f; g = t; b = m; break;
        case 1: r = q; g = 1.0f; b = m; break;
        case 2: r = m; g = 1.0f; b = t; break;
        case 3: r = m; g = q; b = 1.0f; break;
        case 4: r = t; g = m; b = 1.0f; break;
        default: r = 1.0f; g = m; b = q; break;
    }
    int ri = (int)(r * 255.0f + 0.5f);
    int gi = (int)(g * 255.0f + 0.5f);
    int bi = (int)(b * 255.0f + 0.5f);
    UIColor *col = [UIColor colorWithRed:r green:g blue:b alpha:1.0f];
    _thumb.backgroundColor = col;
    if (_swatchView) _swatchView.backgroundColor = col;
    [_selectedHex release];
    _selectedHex = [[NSString alloc] initWithFormat:@"#%02X%02X%02X", ri, gi, bi];
    if (_hexLabel) _hexLabel.text = _selectedHex;
}

- (void)touchesBegan:(NSSet *)touches withEvent:(UIEvent *)event {
    if (_parentScroll) _parentScroll.scrollEnabled = NO;
    [self pickAtPoint:[[touches anyObject] locationInView:self]];
}

- (void)touchesMoved:(NSSet *)touches withEvent:(UIEvent *)event {
    [self pickAtPoint:[[touches anyObject] locationInView:self]];
}

- (void)touchesEnded:(NSSet *)touches withEvent:(UIEvent *)event {
    [self pickAtPoint:[[touches anyObject] locationInView:self]];
    if (_parentScroll) _parentScroll.scrollEnabled = YES;
    if (_target && _action && [_target respondsToSelector:_action]) {
        [_target performSelector:_action withObject:self];
    }
}

- (void)touchesCancelled:(NSSet *)touches withEvent:(UIEvent *)event {
    if (_parentScroll) _parentScroll.scrollEnabled = YES;
}
@end

// ---------------------------------------------------------------------------
// Touch-to-Mouse Interactive View for PC Screen Preview (Move, Tap=Click, 2-Finger=RightClick)
// ---------------------------------------------------------------------------
@interface ScreenTouchView : UIView {
    UIImageView *_imageView;
    id _target;
    SEL _action;
    BOOL _directMode;
    CGPoint _startPt;
    CGPoint _prevPt;
    BOOL _moved;
    BOOL _twoFinger;
    double _lastSendTs;
    uint8_t _lastKind;
    uint16_t _lastNX;
    uint16_t _lastNY;
}
@property (nonatomic, assign) UIImageView *imageView;
@property (nonatomic, assign) id target;
@property (nonatomic, assign) SEL action;
@property (nonatomic, assign) BOOL directMode;
@property (nonatomic, readonly) uint8_t lastKind;
@property (nonatomic, readonly) uint16_t lastNX;
@property (nonatomic, readonly) uint16_t lastNY;
@end

@implementation ScreenTouchView
@synthesize imageView = _imageView, target = _target, action = _action, directMode = _directMode, lastKind = _lastKind, lastNX = _lastNX, lastNY = _lastNY;

- (id)initWithFrame:(CGRect)frame {
    self = [super initWithFrame:frame];
    if (self) {
        self.backgroundColor = [UIColor clearColor];
        self.multipleTouchEnabled = YES;
        _directMode = YES;
    }
    return self;
}

- (BOOL)computeNormForPoint:(CGPoint)pt outNX:(uint16_t *)outNX outNY:(uint16_t *)outNY {
    CGRect b = self.bounds;
    CGRect imgRect = b;
    if (_imageView && _imageView.image) {
        CGSize isz = _imageView.image.size;
        if (isz.width > 1.0f && isz.height > 1.0f && b.size.width > 1.0f && b.size.height > 1.0f) {
            CGFloat sx = b.size.width / isz.width;
            CGFloat sy = b.size.height / isz.height;
            CGFloat sc = MIN(sx, sy);
            CGFloat rw = isz.width * sc;
            CGFloat rh = isz.height * sc;
            imgRect = CGRectMake((b.size.width - rw) * 0.5f, (b.size.height - rh) * 0.5f, rw, rh);
        }
    }
    if (imgRect.size.width < 1.0f || imgRect.size.height < 1.0f) return NO;
    float nx = (float)((pt.x - imgRect.origin.x) / imgRect.size.width);
    float ny = (float)((pt.y - imgRect.origin.y) / imgRect.size.height);
    if (nx < 0.0f) nx = 0.0f;
    if (nx > 1.0f) nx = 1.0f;
    if (ny < 0.0f) ny = 0.0f;
    if (ny > 1.0f) ny = 1.0f;
    *outNX = (uint16_t)(nx * 65535.0f + 0.5f);
    *outNY = (uint16_t)(ny * 65535.0f + 0.5f);
    return YES;
}

- (void)emitKind:(uint8_t)kind pt:(CGPoint)pt {
    uint16_t nx = 0, ny = 0;
    if (![self computeNormForPoint:pt outNX:&nx outNY:&ny]) return;
    _lastKind = kind;
    _lastNX = nx;
    _lastNY = ny;
    if (_target && _action && [_target respondsToSelector:_action]) {
        [_target performSelector:_action withObject:self];
    }
}

- (void)emitRelKind:(uint8_t)kind dx:(int16_t)dx dy:(int16_t)dy {
    _lastKind = kind;
    _lastNX = (uint16_t)dx;
    _lastNY = (uint16_t)dy;
    if (_target && _action && [_target respondsToSelector:_action]) {
        [_target performSelector:_action withObject:self];
    }
}

- (void)touchesBegan:(NSSet *)touches withEvent:(UIEvent *)event {
    NSArray *all = [[event allTouches] allObjects];
    if ([all count] >= 2) {
        _twoFinger = YES;
        CGPoint p = [[all objectAtIndex:0] locationInView:self];
        _prevPt = p;
        if (_directMode) [self emitKind:0 pt:p];
        return;
    }
    _twoFinger = NO;
    _moved = NO;
    _startPt = [[touches anyObject] locationInView:self];
    _prevPt = _startPt;
    _lastSendTs = CFAbsoluteTimeGetCurrent();
    if (_directMode) {
        [self emitKind:0 pt:_startPt];
    }
}

- (void)touchesMoved:(NSSet *)touches withEvent:(UIEvent *)event {
    CGPoint p = [[touches anyObject] locationInView:self];
    CGFloat tdx = p.x - _startPt.x;
    CGFloat tdy = p.y - _startPt.y;
    if (tdx * tdx + tdy * tdy > 144.0f) _moved = YES; // >12px = drag move
    double now = CFAbsoluteTimeGetCurrent();
    if (now - _lastSendTs >= 0.016) { // 60 Hz smooth cursor
        _lastSendTs = now;
        if (_directMode) {
            [self emitKind:0 pt:p];
        } else {
            int16_t rx = (int16_t)((p.x - _prevPt.x) * 2.2f);
            int16_t ry = (int16_t)((p.y - _prevPt.y) * 2.2f);
            _prevPt = p;
            if (rx != 0 || ry != 0) {
                [self emitRelKind:10 dx:rx dy:ry];
            }
        }
    }
}

- (void)touchesEnded:(NSSet *)touches withEvent:(UIEvent *)event {
    CGPoint p = [[touches anyObject] locationInView:self];
    if (_twoFinger) {
        _twoFinger = NO;
        if (_directMode) [self emitKind:2 pt:p];
        else [self emitRelKind:12 dx:0 dy:0];
    } else if (!_moved) {
        if (_directMode) [self emitKind:1 pt:p];
        else [self emitRelKind:11 dx:0 dy:0];
    } else {
        if (_directMode) [self emitKind:0 pt:p];
    }
}
@end

@interface DeckViewController : UIViewController <UITextFieldDelegate, UIActionSheetDelegate, UIAlertViewDelegate> {
    UIView *_topHeader;
    UIView *_battFill;
    UILabel *_battLabel;
    UIView *_openDeckView;
    UIView *_monitoringView;
    UIView *_mixerView;
    UIScrollView *_appsScroll;
    UIScrollView *_discordScroll;
    UILabel *_discordHeaderLbl;
    UIView *_bottomBar;
    UIView *_pillTrack;
    UIView *_pillThumb;
    NSMutableArray *_pillButtons;
    UIView *_statusDot;
    UILabel *_statusLabel;
    UIView *_dimmerView;

    // OLED Clock / Screensaver (#5) & Bottom-bar PC Volume Slider
    NSTimer *_disconnectSleepTimer;
    NSString *_transportName;
    UIButton *_clockBtn;
    UIView *_volBox;
    UIView *_battShell;
    UIView *_battTip;
    UIButton *_smartHomeBtn;
    UIButton *_barMuteBtn;
    UISlider *_barVolSlider;
    UILabel *_barVolLabel;
    BOOL _isDraggingBarVol;
    UIView *_clockOverlay;
    UIView *_shutdownOverlay;
    UIView *_termOverlay;
    UIScrollView *_termScroll;
    TerminalCanvasView *_termCanvas;
    UIView *_termInputBar;
    UITextField *_termField;
    NSMutableString *_termBuffer;
    NSMutableArray *_termHistory;
    NSInteger _termHistIdx;
    UIView *_clipBackdrop;
    UIView *_clipPanel;
    UIView *_clipListView;
    UILabel *_clipFeedbackLbl;
    NSArray *_clipboardItems;
    UIView *_queueBackdrop;
    UIView *_queuePanel;
    UIScrollView *_queueScroll;
    UILabel *_queueTitleLbl;
    NSArray *_ciderQueueItems;
    NSMutableDictionary *_queueArtViews;
    UILabel *_bigClockLabel;
    UILabel *_bigDateLabel;
    UIImageView *_npArtView;
    UILabel *_npTitleLabel;
    UILabel *_npArtistLabel;
    UIImage *_npArtwork;

    // Bottom-left Control Dashboard (All PC Brightness, iPad Brightness, Main Monitor Input, PC Audio Output)
    UIButton *_screenBtn;
    UIView *_screenBackdrop;
    UIView *_screenPanel;
    UILabel *_brightValLabel;
    UISlider *_brightSlider;
    UILabel *_ipadBrightValLabel;
    UISlider *_ipadBrightSlider;
    UIScrollView *_sinksContainer;
    NSArray *_audioSinks;
    NSArray *_mixerApps;
    NSDictionary *_discordVoice;
    NSDictionary *_nowPlaying;
    NSDictionary *_smartHome;
    UIView *_smartHomeOverlay;
    UIScrollView *_smartHomeList;
    NSMutableArray *_smartHomeCmds;
    NSMutableArray *_smartHomeBrightDevIds;
    NSMutableDictionary *_smartHomeBrightLabels;

    // Full-Screen Monitoring Detail Overlay (Left: Curve, Right: Top Apps + Quit)
    UIView *_monDetailOverlay;
    UIView *_monDetailAccentDot;
    UILabel *_monDetailTitleLbl;
    UILabel *_monDetailValLbl;
    UILabel *_monDetailSubLbl;
    SparklineView *_monDetailGraph;
    UILabel *_monDetailListHdr;
    UIScrollView *_monDetailProcScroll;
    NSInteger _monDetailIdx;
    NSString *_monDetailMetric;
    UIColor *_monDetailAccent;
    NSArray *_monDetailProcs;

    // Full-Screen Antigravity Local Sessions Viewer (Markdown + Live Input)
    UIView *_agyOverlay;
    UIView *_agyLeftCard;
    UIButton *_agySlimRailBtn;
    UIButton *_agyCollapseBtn;
    UIView *_agyRightCard;
    UIScrollView *_agySessScroll;
    UIWebView *_agyWebView;
    UIView *_agyInputBar;
    UITextField *_agyInputField;
    UIButton *_agySendBtn;
    UILabel *_agyLogHdr;
    UIButton *_agyStopBtn;
    NSArray *_agySessions;
    NSString *_agySelectedId;
    NSString *_agyMenuConvId;
    NSString *_agyMenuTitle;
    BOOL _agyMenuIsPinned;
    BOOL _agyMenuIsActive;
    BOOL _agySidebarCollapsed;
    uint64_t _agyLastHtmlHash;

    // Full-Screen On-Demand PC Screen Preview Overlay (0% CPU when closed!)
    UIView *_scrPrevOverlay;
    UIImageView *_scrPrevIV;
    volatile int _scrFrameBusy;
    ScreenTouchView *_scrTouchView;
    UIButton *_scrModeTrack;
    UIView *_scrModeThumb;
    UILabel *_scrModeLbl;
    UIButton *_scrKbdBtn;
    UITextField *_scrKeyField;
    BOOL _scrDirectMode;
    UILabel *_scrPrevTitleLbl;
    BOOL _isDraggingMixerSlider;
    int _pcBrightness;

    NSDictionary *_config;
    NSDictionary *_widgets;
    NSDictionary *_toggleStates;
    NSMutableDictionary *_odImages;     // NSNumber(pos) -> UIImage
    NSMutableDictionary *_odImgCache;   // NSNumber(uint64 hash) -> pre-rounded UIImage (LRU 128)
    NSMutableArray *_odImgCacheOrder;
    NSString *_odDiskCacheDir;          // Persistent Documents/ipad_deck_cache/od_icons (never purged!)
    NSString *_assetDiskCacheDir;       // Persistent Documents/ipad_deck_cache/assets (app icons, Discord PPs, Cider covers!)
    NSMutableDictionary *_assetImages;  // NSString(path) -> UIImage
    NSMutableDictionary *_odButtons;    // NSNumber(pos) -> UIButton
    NSMutableDictionary *_widgetLabels; // NSNumber(btnIdx) -> UILabel
    NSMutableDictionary *_widgetSubLabels; // NSNumber(btnIdx) -> UILabel
    NSMutableDictionary *_widgetGraphs; // NSNumber(btnIdx) -> SparklineView

    BOOL _usbConnected;
    BOOL _odConnected;
    NSInteger _activeTab; // 0 = OpenDeck, 1 = Monitoring, 2 = Mixeur
    NSInteger _currentPage;
    NSInteger _odRows;
    NSInteger _odCols;
    CGFloat _odKeySize;
    BOOL _odPrewarmStarted;
    NSInteger _brightness;

    int _clientSock;
    pthread_mutex_t _sockMutex;

    NSTimer *_volRepeatTimer;
    int8_t _volRepeatDelta;
    BOOL _volRepeatStarted;
}
- (void)startUSBServer;
@end

@implementation DeckViewController

- (id)init {
    self = [super init];
    if (self) {
        _odImages = [[NSMutableDictionary alloc] init];
        _odImgCache = [[NSMutableDictionary alloc] initWithCapacity:OD_IMG_CACHE_MAX];
        _odImgCacheOrder = [[NSMutableArray alloc] initWithCapacity:OD_IMG_CACHE_MAX];
        NSArray *ddirs = NSSearchPathForDirectoriesInDomains(NSDocumentDirectory, NSUserDomainMask, YES);
        NSString *dbase = ([ddirs count] > 0) ? [ddirs objectAtIndex:0] : NSTemporaryDirectory();
        NSString *cacheRoot = [dbase stringByAppendingPathComponent:@"ipad_deck_cache"];
        _odDiskCacheDir = [[cacheRoot stringByAppendingPathComponent:@"od_icons"] retain];
        _assetDiskCacheDir = [[cacheRoot stringByAppendingPathComponent:@"assets"] retain];
        NSFileManager *fm = [NSFileManager defaultManager];
        [fm createDirectoryAtPath:_odDiskCacheDir withIntermediateDirectories:YES attributes:nil error:nil];
        [fm createDirectoryAtPath:_assetDiskCacheDir withIntermediateDirectories:YES attributes:nil error:nil];
        _assetImages = [[NSMutableDictionary alloc] init];
        // Pre-load saved app icons & Discord avatars from 32GB flash storage into RAM!
        NSArray *savedAssets = [fm contentsOfDirectoryAtPath:_assetDiskCacheDir error:nil];
        for (NSString *fn in savedAssets) {
            if (![fn hasSuffix:@".img"]) continue;
            NSString *origKey = [[fn substringToIndex:[fn length] - 4] stringByReplacingOccurrencesOfString:@"__" withString:@":"];
            NSData *ad = [NSData dataWithContentsOfFile:[_assetDiskCacheDir stringByAppendingPathComponent:fn]];
            if (ad) {
                UIImage *im = [UIImage imageWithData:ad];
                if (im) [_assetImages setObject:im forKey:origKey];
            }
        }
        _odButtons = [[NSMutableDictionary alloc] init];
        _widgetLabels = [[NSMutableDictionary alloc] init];
        _widgetSubLabels = [[NSMutableDictionary alloc] init];
        _widgetGraphs = [[NSMutableDictionary alloc] init];
        _pillButtons = [[NSMutableArray alloc] init];
        _odRows = 3;
        _odCols = 5;
        _odKeySize = 144.0f;
        _brightness = 100;
        _pcBrightness = 100;
        _activeTab = 0;
        _currentPage = 0;
        _clientSock = -1;
        pthread_mutex_init(&_sockMutex, NULL);
    }
    return self;
}

- (void)dealloc {
    [_volRepeatTimer invalidate];
    [_volRepeatTimer release];
    _volRepeatTimer = nil;
    [[NSNotificationCenter defaultCenter] removeObserver:self];
    pthread_mutex_destroy(&_sockMutex);
    [_config release];
    [_widgets release];
    [_toggleStates release];
    [_audioSinks release];
    [_mixerApps release];
    [_discordVoice release];
    [_nowPlaying release];
    [_npArtwork release];
    [_odImages release];
    [_odImgCache release];
    [_odImgCacheOrder release];
    [_odDiskCacheDir release];
    [_assetDiskCacheDir release];
    [_assetImages release];
    [_odButtons release];
    [_widgetLabels release];
    [_widgetSubLabels release];
    [_widgetGraphs release];
    [_pillButtons release];
    [_clipboardItems release];
    [_ciderQueueItems release];
    [_queueArtViews release];
    [_termBuffer release];
    [_termHistory release];
    [super dealloc];
}

- (BOOL)shouldAutorotateToInterfaceOrientation:(UIInterfaceOrientation)o {
    return UIInterfaceOrientationIsLandscape(o);
}

- (void)loadView {
    CGRect bounds = [[UIScreen mainScreen] bounds];
    CGFloat w = MAX(bounds.size.width, bounds.size.height);
    CGFloat h = MIN(bounds.size.width, bounds.size.height);
    UIColor *rootBg = [UIColor colorWithRed:0.067f green:0.075f blue:0.094f alpha:1.0f];

    UIView *root = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h)];
    root.backgroundColor = rootBg;
    root.opaque = YES;
    root.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    self.view = root;
    [root release];

    CGFloat topH = 34.0f;
    CGFloat barH = 62.0f;
    CGRect contentFrame = CGRectMake(0, topH, w, h - topH - barH);

    // Slim top header: mini StreamDeck logo on left + iPad battery indicator on right
    _topHeader = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, topH)];
    _topHeader.backgroundColor = rootBg;
    _topHeader.opaque = YES;
    _topHeader.autoresizingMask = UIViewAutoresizingFlexibleWidth;
    [self.view addSubview:_topHeader];
    [_topHeader release];

    // Mini 2x2 StreamDeck logo (4 tiny opaque squares, zero image overhead)
    UIView *logoBox = [[UIView alloc] initWithFrame:CGRectMake(16, 9, 18, 18)];
    logoBox.backgroundColor = rootBg;
    logoBox.opaque = YES;
    UIColor *lColors[4] = {
        [UIColor colorWithRed:0.18f green:0.44f blue:0.93f alpha:1.0f],
        [UIColor colorWithRed:0.54f green:0.34f blue:0.90f alpha:1.0f],
        [UIColor colorWithRed:0.14f green:0.53f blue:0.21f alpha:1.0f],
        [UIColor colorWithRed:0.85f green:0.21f blue:0.20f alpha:1.0f]
    };
    for (int i = 0; i < 4; i++) {
        UIView *sq = [[UIView alloc] initWithFrame:CGRectMake((i % 2) * 10, (i / 2) * 10, 8, 8)];
        sq.backgroundColor = lColors[i];
        sq.layer.cornerRadius = 2.0f;
        [logoBox addSubview:sq];
        [sq release];
    }
    [_topHeader addSubview:logoBox];
    [logoBox release];

    UILabel *brandLbl = [[UILabel alloc] initWithFrame:CGRectMake(42, 7, 160, 22)];
    brandLbl.backgroundColor = rootBg;
    brandLbl.opaque = YES;
    brandLbl.font = [UIFont boldSystemFontOfSize:13.0f];
    brandLbl.textColor = [UIColor colorWithRed:0.82f green:0.86f blue:0.92f alpha:1.0f];
    brandLbl.text = @"StreamDeck";
    [_topHeader addSubview:brandLbl];
    [brandLbl release];

    _statusDot = [[UIView alloc] initWithFrame:CGRectMake(144, 14, 8, 8)];
    _statusDot.backgroundColor = [UIColor colorWithRed:0.95f green:0.65f blue:0.25f alpha:1.0f];
    _statusDot.layer.cornerRadius = 4.0f;
    [_topHeader addSubview:_statusDot];
    [_statusDot release];

    _statusLabel = [[UILabel alloc] initWithFrame:CGRectMake(158, 7, 160, 22)];
    _statusLabel.backgroundColor = rootBg;
    _statusLabel.opaque = YES;
    _statusLabel.textAlignment = NSTextAlignmentLeft;
    _statusLabel.font = [UIFont boldSystemFontOfSize:12.0f];
    _statusLabel.textColor = [UIColor colorWithRed:0.65f green:0.70f blue:0.78f alpha:1.0f];
    _statusLabel.text = @"Waiting for PC...";
    [_topHeader addSubview:_statusLabel];
    [_statusLabel release];

    // Battery percentage + flat battery icon on top-right
    _battLabel = [[UILabel alloc] initWithFrame:CGRectMake(w - 90, 7, 38, 22)];
    _battLabel.backgroundColor = rootBg;
    _battLabel.opaque = YES;
    _battLabel.textAlignment = NSTextAlignmentRight;
    _battLabel.font = [UIFont boldSystemFontOfSize:12.0f];
    _battLabel.adjustsFontSizeToFitWidth = YES;
    _battLabel.textColor = [UIColor colorWithRed:0.78f green:0.82f blue:0.88f alpha:1.0f];
    _battLabel.text = @"--%";
    _battLabel.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin;
    [_topHeader addSubview:_battLabel];
    [_battLabel release];

    _battShell = [[UIView alloc] initWithFrame:CGRectMake(w - 48, 10, 28, 15)];
    _battShell.backgroundColor = rootBg;
    _battShell.layer.cornerRadius = 3.5f;
    _battShell.layer.borderWidth = 1.5f;
    _battShell.layer.borderColor = [UIColor colorWithRed:0.65f green:0.70f blue:0.78f alpha:1.0f].CGColor;
    _battShell.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin;
    [_topHeader addSubview:_battShell];
    [_battShell release];

    _battTip = [[UIView alloc] initWithFrame:CGRectMake(w - 19, 14, 3, 7)];
    _battTip.backgroundColor = [UIColor colorWithRed:0.65f green:0.70f blue:0.78f alpha:1.0f];
    _battTip.layer.cornerRadius = 1.0f;
    _battTip.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin;
    [_topHeader addSubview:_battTip];
    [_battTip release];

    _battFill = [[UIView alloc] initWithFrame:CGRectMake(2.5f, 2.5f, 23.0f, 10.0f)];
    _battFill.backgroundColor = [UIColor colorWithRed:0.25f green:0.82f blue:0.45f alpha:1.0f];
    _battFill.layer.cornerRadius = 1.5f;
    [_battShell addSubview:_battFill];
    [_battFill release];

    [[UIDevice currentDevice] setBatteryMonitoringEnabled:YES];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(updateBatteryUI) name:UIDeviceBatteryLevelDidChangeNotification object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(updateBatteryUI) name:UIDeviceBatteryStateDidChangeNotification object:nil];
    [self updateBatteryUI];
    [self performSelector:@selector(updateBatteryUI) withObject:nil afterDelay:1.0];
    [NSTimer scheduledTimerWithTimeInterval:30.0 target:self selector:@selector(updateBatteryUI) userInfo:nil repeats:YES];

    // Persistent pre-built containers (instant 0ms switching!)
    _openDeckView = [[UIView alloc] initWithFrame:contentFrame];
    _openDeckView.backgroundColor = rootBg;
    _openDeckView.opaque = YES;
    _openDeckView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:_openDeckView];
    [_openDeckView release];

    _monitoringView = [[UIView alloc] initWithFrame:contentFrame];
    _monitoringView.backgroundColor = rootBg;
    _monitoringView.opaque = YES;
    _monitoringView.hidden = YES;
    _monitoringView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:_monitoringView];
    [_monitoringView release];

    _mixerView = [[UIView alloc] initWithFrame:contentFrame];
    _mixerView.backgroundColor = rootBg;
    _mixerView.opaque = YES;
    _mixerView.hidden = YES;
    _mixerView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:_mixerView];
    [_mixerView release];
    [self buildMixerSkeletonInRect:contentFrame];

    // Bottom floating pill bar (iOS 27 flat style, zero blur/shadow overhead)
    _bottomBar = [[UIView alloc] initWithFrame:CGRectMake(0, h - barH, w, barH)];
    _bottomBar.backgroundColor = rootBg;
    _bottomBar.opaque = YES;
    _bottomBar.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleTopMargin;
    [self.view addSubview:_bottomBar];
    [_bottomBar release];

    CGFloat trackW = 340.0f;
    CGFloat trackH = 42.0f;
    _pillTrack = [[UIView alloc] initWithFrame:CGRectMake(w - trackW - 142.0f, 8, trackW, trackH)];
    _pillTrack.backgroundColor = [UIColor colorWithRed:0.114f green:0.129f blue:0.165f alpha:1.0f];
    _pillTrack.layer.cornerRadius = 21.0f;
    _pillTrack.layer.borderWidth = 1.0f;
    _pillTrack.layer.borderColor = [UIColor colorWithRed:0.20f green:0.23f blue:0.29f alpha:1.0f].CGColor;
    _pillTrack.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin;
    [_bottomBar addSubview:_pillTrack];
    [_pillTrack release];

    _pillThumb = [[UIView alloc] initWithFrame:CGRectMake(3, 3, (trackW - 6) / 2.0f, trackH - 6)];
    _pillThumb.backgroundColor = [UIColor colorWithRed:0.43f green:0.25f blue:0.79f alpha:1.0f];
    _pillThumb.layer.cornerRadius = 18.0f;
    _pillThumb.userInteractionEnabled = NO;
    [_pillTrack addSubview:_pillThumb];
    [_pillThumb release];

    UISwipeGestureRecognizer *swipeLeft = [[UISwipeGestureRecognizer alloc] initWithTarget:self action:@selector(onPillSwipe:)];
    swipeLeft.direction = UISwipeGestureRecognizerDirectionLeft;
    [_pillTrack addGestureRecognizer:swipeLeft];
    [swipeLeft release];

    UISwipeGestureRecognizer *swipeRight = [[UISwipeGestureRecognizer alloc] initWithTarget:self action:@selector(onPillSwipe:)];
    swipeRight.direction = UISwipeGestureRecognizerDirectionRight;
    [_pillTrack addGestureRecognizer:swipeRight];
    [swipeRight release];

    // Bottom-left OLED Clock / Screensaver button
    _clockBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _clockBtn.frame = CGRectMake(14.0f, 10, 96.0f, 38.0f);
    _clockBtn.backgroundColor = [UIColor colorWithRed:0.114f green:0.129f blue:0.165f alpha:1.0f];
    _clockBtn.layer.cornerRadius = 19.0f;
    _clockBtn.layer.borderWidth = 1.0f;
    _clockBtn.layer.borderColor = [UIColor colorWithRed:0.22f green:0.26f blue:0.34f alpha:1.0f].CGColor;
    _clockBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [_clockBtn setTitle:@"Clock" forState:UIControlStateNormal];
    [_clockBtn setTitleColor:[UIColor colorWithRed:0.86f green:0.90f blue:0.96f alpha:1.0f] forState:UIControlStateNormal];
    [_clockBtn addTarget:self action:@selector(onOpenClockOverlay) forControlEvents:UIControlEventTouchDown];
    [_bottomBar addSubview:_clockBtn];

    // Global PC Volume Slider right to the left of the pill selector!
    CGFloat volBoxX = 120.0f;
    CGFloat volBoxW = MAX(180.0f, w - 142.0f - 396.0f - volBoxX - 14.0f);
    _volBox = [[UIView alloc] initWithFrame:CGRectMake(volBoxX, 10, volBoxW, 38.0f)];
    _volBox.backgroundColor = [UIColor colorWithRed:0.114f green:0.129f blue:0.165f alpha:1.0f];
    _volBox.layer.cornerRadius = 19.0f;
    _volBox.layer.borderWidth = 1.0f;
    _volBox.layer.borderColor = [UIColor colorWithRed:0.20f green:0.23f blue:0.29f alpha:1.0f].CGColor;
    [_bottomBar addSubview:_volBox];
    [_volBox release];

    _barMuteBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _barMuteBtn.frame = CGRectMake(6, 5, 48, 28);
    _barMuteBtn.backgroundColor = [UIColor colorWithRed:0.18f green:0.21f blue:0.28f alpha:1.0f];
    _barMuteBtn.layer.cornerRadius = 14.0f;
    _barMuteBtn.titleLabel.font = [UIFont boldSystemFontOfSize:11.0f];
    [_barMuteBtn setTitle:@"SOUND" forState:UIControlStateNormal];
    [_barMuteBtn addTarget:self action:@selector(onBarMuteTap) forControlEvents:UIControlEventTouchDown];
    [_volBox addSubview:_barMuteBtn];

    _barVolSlider = [[UISlider alloc] initWithFrame:CGRectMake(60, 5, volBoxW - 116, 28)];
    _barVolSlider.minimumValue = 0.0f;
    _barVolSlider.maximumValue = 100.0f;
    _barVolSlider.value = 70.0f;
    _barVolSlider.continuous = YES;
    [_barVolSlider addTarget:self action:@selector(onBarVolDown) forControlEvents:UIControlEventTouchDown];
    [_barVolSlider addTarget:self action:@selector(onBarVolChanged:) forControlEvents:UIControlEventValueChanged];
    [_barVolSlider addTarget:self action:@selector(onBarVolUp) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];
    [_volBox addSubview:_barVolSlider];
    [_barVolSlider release];

    _barVolLabel = [[UILabel alloc] initWithFrame:CGRectMake(volBoxW - 52, 5, 44, 28)];
    _barVolLabel.backgroundColor = _volBox.backgroundColor;
    _barVolLabel.opaque = YES;
    _barVolLabel.textAlignment = NSTextAlignmentRight;
    _barVolLabel.font = [UIFont boldSystemFontOfSize:12.0f];
    _barVolLabel.textColor = [UIColor colorWithRed:0.95f green:0.65f blue:0.25f alpha:1.0f];
    _barVolLabel.text = @"70%";
    [_volBox addSubview:_barVolLabel];
    [_barVolLabel release];

    // Bottom-right Control Dashboard button (flat pill)
    _screenBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _screenBtn.frame = CGRectMake(w - 130.0f, 10, 114.0f, 38.0f);
    _screenBtn.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin;
    _screenBtn.backgroundColor = [UIColor colorWithRed:0.114f green:0.129f blue:0.165f alpha:1.0f];
    _screenBtn.layer.cornerRadius = 19.0f;
    _screenBtn.layer.borderWidth = 1.0f;
    _screenBtn.layer.borderColor = [UIColor colorWithRed:0.22f green:0.26f blue:0.34f alpha:1.0f].CGColor;
    _screenBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [_screenBtn setTitle:@"Controls" forState:UIControlStateNormal];
    [_screenBtn setTitleColor:[UIColor colorWithRed:0.86f green:0.90f blue:0.96f alpha:1.0f] forState:UIControlStateNormal];
    [_screenBtn addTarget:self action:@selector(onToggleScreenDash:) forControlEvents:UIControlEventTouchDown];
    [_bottomBar addSubview:_screenBtn];

    _dimmerView = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h)];
    _dimmerView.backgroundColor = [UIColor blackColor];
    _dimmerView.alpha = 0.0f;
    _dimmerView.hidden = YES;
    _dimmerView.userInteractionEnabled = NO;
    _dimmerView.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view addSubview:_dimmerView];
    [_dimmerView release];

    [self buildScreenDashboardInWidth:w height:h];
    [self buildClockOverlayInWidth:w height:h];
    [self rebuildPillButtons];
    [self rebuildOpenDeckView];
    [self rebuildMonitoringView];
    [self startUSBServer];
}

// ---------------------------------------------------------------------------
// OLED Clock / Now Playing Screensaver (#5)
// ---------------------------------------------------------------------------
- (void)buildClockOverlayInWidth:(CGFloat)w height:(CGFloat)h {
    _clockOverlay = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h)];
    _clockOverlay.backgroundColor = [UIColor blackColor];
    _clockOverlay.opaque = YES;
    _clockOverlay.hidden = YES;
    _clockOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;

    // Background dismiss button (so tapping media controls never closes the clock)
    UIButton *dismissBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    dismissBtn.frame = CGRectMake(0, 0, w, h);
    dismissBtn.backgroundColor = [UIColor blackColor];
    [dismissBtn addTarget:self action:@selector(onCloseClockOverlay) forControlEvents:UIControlEventTouchDown];
    [_clockOverlay addSubview:dismissBtn];

    _bigClockLabel = [[UILabel alloc] initWithFrame:CGRectMake(0, floorf(h * 0.13f), w, 130)];
    _bigClockLabel.backgroundColor = [UIColor blackColor];
    _bigClockLabel.opaque = YES;
    _bigClockLabel.userInteractionEnabled = NO;
    _bigClockLabel.textAlignment = NSTextAlignmentCenter;
    _bigClockLabel.font = [UIFont boldSystemFontOfSize:118.0f];
    _bigClockLabel.textColor = [UIColor whiteColor];
    _bigClockLabel.text = @"00:00";
    [_clockOverlay addSubview:_bigClockLabel];
    [_bigClockLabel release];

    _bigDateLabel = [[UILabel alloc] initWithFrame:CGRectMake(0, floorf(h * 0.13f) + 132, w, 34)];
    _bigDateLabel.backgroundColor = [UIColor blackColor];
    _bigDateLabel.opaque = YES;
    _bigDateLabel.userInteractionEnabled = NO;
    _bigDateLabel.textAlignment = NSTextAlignmentCenter;
    _bigDateLabel.font = [UIFont systemFontOfSize:22.0f];
    _bigDateLabel.textColor = [UIColor colorWithRed:0.55f green:0.60f blue:0.68f alpha:1.0f];
    _bigDateLabel.text = @"";
    [_clockOverlay addSubview:_bigDateLabel];
    [_bigDateLabel release];

    // Cider 4 Now Playing card + media controls at bottom center of OLED screen
    CGFloat cardW = 580.0f;
    CGFloat cardH = 192.0f;
    UIView *npCard = [[UIView alloc] initWithFrame:CGRectMake(floorf((w - cardW) / 2.0f), floorf(h * 0.52f), cardW, cardH)];
    npCard.backgroundColor = [UIColor colorWithRed:0.06f green:0.065f blue:0.08f alpha:1.0f];
    npCard.opaque = YES;
    npCard.layer.cornerRadius = 20.0f;
    npCard.layer.borderWidth = 1.0f;
    npCard.layer.borderColor = [UIColor colorWithRed:0.15f green:0.17f blue:0.22f alpha:1.0f].CGColor;
    [_clockOverlay addSubview:npCard];
    [npCard release];

    _npArtView = [[UIImageView alloc] initWithFrame:CGRectMake(14, 14, 102, 102)];
    _npArtView.backgroundColor = [UIColor colorWithRed:0.11f green:0.12f blue:0.16f alpha:1.0f];
    _npArtView.contentMode = UIViewContentModeScaleAspectFill;
    _npArtView.layer.cornerRadius = 12.0f;
    _npArtView.layer.masksToBounds = YES;
    [npCard addSubview:_npArtView];
    [_npArtView release];

    _npTitleLabel = [[UILabel alloc] initWithFrame:CGRectMake(132, 26, cardW - 148, 34)];
    _npTitleLabel.backgroundColor = [UIColor colorWithRed:0.06f green:0.065f blue:0.08f alpha:1.0f];
    _npTitleLabel.opaque = YES;
    _npTitleLabel.font = [UIFont boldSystemFontOfSize:22.0f];
    _npTitleLabel.textColor = [UIColor whiteColor];
    _npTitleLabel.text = @"Cider 4";
    [npCard addSubview:_npTitleLabel];
    [_npTitleLabel release];

    _npArtistLabel = [[UILabel alloc] initWithFrame:CGRectMake(132, 64, cardW - 148, 28)];
    _npArtistLabel.backgroundColor = [UIColor colorWithRed:0.06f green:0.065f blue:0.08f alpha:1.0f];
    _npArtistLabel.opaque = YES;
    _npArtistLabel.font = [UIFont systemFontOfSize:17.0f];
    _npArtistLabel.textColor = [UIColor colorWithRed:0.62f green:0.67f blue:0.76f alpha:1.0f];
    _npArtistLabel.text = @"Paused";
    [npCard addSubview:_npArtistLabel];
    [_npArtistLabel release];

    // Media transport buttons: Previous | Play/Pause | Next
    NSArray *mTitles = [NSArray arrayWithObjects:@"|<  Prec.", @"Play / Pause", @"Suiv.  >|", nil];
    CGFloat btnGap = 12.0f;
    CGFloat btnW = floorf((cardW - 28.0f - btnGap * 2.0f) / 3.0f);
    CGFloat btnY = 130.0f;
    for (int i = 0; i < 3; i++) {
        UIButton *mb = [UIButton buttonWithType:UIButtonTypeCustom];
        mb.frame = CGRectMake(14.0f + i * (btnW + btnGap), btnY, btnW, 48.0f);
        mb.tag = i + 1; // 1=prev, 2=playpause, 3=next
        mb.backgroundColor = (i == 1)
            ? [UIColor colorWithRed:0.15f green:0.20f blue:0.30f alpha:1.0f]
            : [UIColor colorWithRed:0.10f green:0.115f blue:0.15f alpha:1.0f];
        mb.layer.cornerRadius = 12.0f;
        mb.layer.borderWidth = 1.0f;
        mb.layer.borderColor = (i == 1)
            ? [UIColor colorWithRed:0.28f green:0.42f blue:0.65f alpha:1.0f].CGColor
            : [UIColor colorWithRed:0.18f green:0.21f blue:0.27f alpha:1.0f].CGColor;
        mb.titleLabel.font = [UIFont boldSystemFontOfSize:16.0f];
        [mb setTitle:[mTitles objectAtIndex:i] forState:UIControlStateNormal];
        [mb setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
        [mb setTitleColor:[UIColor colorWithRed:0.55f green:0.75f blue:1.0f alpha:1.0f] forState:UIControlStateHighlighted];
        [mb addTarget:self action:@selector(onClockMediaTap:) forControlEvents:UIControlEventTouchDown];
        [npCard addSubview:mb];
    }

    UILabel *hintLbl = [[UILabel alloc] initWithFrame:CGRectMake(0, h - 38, w, 24)];
    hintLbl.backgroundColor = [UIColor blackColor];
    hintLbl.opaque = YES;
    hintLbl.userInteractionEnabled = NO;
    hintLbl.textAlignment = NSTextAlignmentCenter;
    hintLbl.font = [UIFont systemFontOfSize:12.0f];
    hintLbl.textColor = [UIColor colorWithRed:0.32f green:0.35f blue:0.42f alpha:1.0f];
    hintLbl.text = @"Tap screen to return to StreamDeck";
    [_clockOverlay addSubview:hintLbl];
    [hintLbl release];

    [self.view addSubview:_clockOverlay];
    [_clockOverlay release];

    [self updateClockOverlayText];
    [NSTimer scheduledTimerWithTimeInterval:5.0 target:self selector:@selector(updateClockOverlayText) userInfo:nil repeats:YES];
}

- (void)onClockMediaTap:(UIButton *)sender {
    uint8_t cmd = (uint8_t)sender.tag;
    [self sendFrameType:MSG_MEDIA_CMD payload:&cmd length:1];
}

- (void)updateClockOverlayText {
    NSDate *now = [NSDate date];
    NSDateFormatter *tf = [[NSDateFormatter alloc] init];
    [tf setDateFormat:@"HH:mm"];
    _bigClockLabel.text = [tf stringFromDate:now];
    [tf setDateFormat:@"EEEE d MMMM"];
    _bigDateLabel.text = [[tf stringFromDate:now] capitalizedString];
    [tf release];
}

- (void)onBarVolDown { _isDraggingBarVol = YES; }
- (void)onBarVolUp { _isDraggingBarVol = NO; }

- (void)onBarVolChanged:(UISlider *)slider {
    uint8_t v = (uint8_t)(slider.value + 0.5f);
    _barVolLabel.text = [NSString stringWithFormat:@"%d%%", v];
    [self sendFrameType:MSG_VOLUME_SET payload:&v length:1];
}

- (void)onBarMuteTap {
    int8_t zero = 0;
    [self sendFrameType:MSG_VOLUME payload:&zero length:1];
}

- (void)onOpenClockOverlay {
    [self onCloseScreenDash];
    [self updateClockOverlayText];
    _clockOverlay.hidden = NO;
}

- (void)onCloseClockOverlay {
    _clockOverlay.hidden = YES;
}

- (void)showShutdownConfirmOverlay {
    if (_shutdownOverlay) {
        _shutdownOverlay.hidden = NO;
        [self.view bringSubviewToFront:_shutdownOverlay];
        return;
    }
    CGRect b = self.view.bounds;
    _shutdownOverlay = [[UIView alloc] initWithFrame:b];
    _shutdownOverlay.backgroundColor = [UIColor colorWithWhite:0.0f alpha:0.72f];
    _shutdownOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;

    UIButton *bgBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    bgBtn.frame = b;
    [bgBtn addTarget:self action:@selector(onCancelShutdown) forControlEvents:UIControlEventTouchDown];
    [_shutdownOverlay addSubview:bgBtn];

    CGFloat cw = 520.0f, ch = 204.0f;
    UIView *card = [[UIView alloc] initWithFrame:CGRectMake(floorf((b.size.width - cw) / 2.0f), b.size.height - ch - 22.0f, cw, ch)];
    card.backgroundColor = [UIColor colorWithRed:0.10f green:0.115f blue:0.15f alpha:1.0f];
    card.opaque = YES;
    card.layer.cornerRadius = 20.0f;
    card.layer.borderWidth = 2.0f;
    card.layer.borderColor = [UIColor colorWithRed:0.85f green:0.22f blue:0.22f alpha:1.0f].CGColor;
    [_shutdownOverlay addSubview:card];

    UILabel *title = [[UILabel alloc] initWithFrame:CGRectMake(20, 22, cw - 40, 34)];
    title.backgroundColor = card.backgroundColor;
    title.opaque = YES;
    title.textAlignment = NSTextAlignmentCenter;
    title.font = [UIFont boldSystemFontOfSize:24.0f];
    title.textColor = [UIColor whiteColor];
    title.text = @"PC Power";
    [card addSubview:title];
    [title release];

    UILabel *sub = [[UILabel alloc] initWithFrame:CGRectMake(20, 60, cw - 40, 26)];
    sub.backgroundColor = card.backgroundColor;
    sub.opaque = YES;
    sub.textAlignment = NSTextAlignmentCenter;
    sub.font = [UIFont systemFontOfSize:15.0f];
    sub.textColor = [UIColor colorWithRed:0.65f green:0.70f blue:0.78f alpha:1.0f];
    sub.text = @"Restart or shut down the computer now?";
    [card addSubview:sub];
    [sub release];

    UIButton *cancelBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    cancelBtn.frame = CGRectMake(20, 122, 148, 56);
    cancelBtn.backgroundColor = [UIColor colorWithRed:0.19f green:0.22f blue:0.29f alpha:1.0f];
    cancelBtn.layer.cornerRadius = 12.0f;
    cancelBtn.titleLabel.font = [UIFont boldSystemFontOfSize:16.0f];
    [cancelBtn setTitle:@"Cancel" forState:UIControlStateNormal];
    [cancelBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [cancelBtn addTarget:self action:@selector(onCancelShutdown) forControlEvents:UIControlEventTouchDown];
    [card addSubview:cancelBtn];

    UIButton *rebootBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    rebootBtn.frame = CGRectMake(186, 122, 148, 56);
    rebootBtn.backgroundColor = [UIColor colorWithRed:0.85f green:0.47f blue:0.04f alpha:1.0f];
    rebootBtn.layer.cornerRadius = 12.0f;
    rebootBtn.titleLabel.font = [UIFont boldSystemFontOfSize:16.0f];
    [rebootBtn setTitle:@"Restart" forState:UIControlStateNormal];
    [rebootBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [rebootBtn addTarget:self action:@selector(onConfirmReboot) forControlEvents:UIControlEventTouchUpInside];
    [card addSubview:rebootBtn];

    UIButton *okBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    okBtn.frame = CGRectMake(352, 122, 148, 56);
    okBtn.backgroundColor = [UIColor colorWithRed:0.86f green:0.20f blue:0.20f alpha:1.0f];
    okBtn.layer.cornerRadius = 12.0f;
    okBtn.titleLabel.font = [UIFont boldSystemFontOfSize:16.0f];
    [okBtn setTitle:@"Shut Down" forState:UIControlStateNormal];
    [okBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [okBtn addTarget:self action:@selector(onConfirmShutdown) forControlEvents:UIControlEventTouchUpInside];
    [card addSubview:okBtn];

    [card release];
    [self.view addSubview:_shutdownOverlay];
    [_shutdownOverlay release];
}

- (void)onCancelShutdown {
    _shutdownOverlay.hidden = YES;
}

- (void)onConfirmReboot {
    _shutdownOverlay.hidden = YES;
    const char *cmd = "reboot";
    [self sendFrameType:MSG_SHUTDOWN_CONFIRM payload:cmd length:6];
}

- (void)onConfirmShutdown {
    _shutdownOverlay.hidden = YES;
    const char *cmd = "shutdown";
    [self sendFrameType:MSG_SHUTDOWN_CONFIRM payload:cmd length:8];
}

// Dynamically register bundled TTF fonts into CoreText at runtime (works 100% on iOS 5.1.1 without uicache!)
static void registerBundledFontsOnce(void) {
    static BOOL done = NO;
    if (done) return;
    done = YES;
    typedef BOOL (*RegFontFn)(CGFontRef, CFErrorRef *);
    void *ct = dlopen("/System/Library/Frameworks/CoreText.framework/CoreText", RTLD_LAZY);
    if (!ct) return;
    RegFontFn fnReg = (RegFontFn)dlsym(ct, "CTFontManagerRegisterGraphicsFont");
    if (!fnReg) return;
    NSString *resDir = [[NSBundle mainBundle] resourcePath];
    NSArray *files = [NSArray arrayWithObjects:@"JetBrainsMonoNLNFM-Regular.ttf", @"NotoSansSymbols2-Regular.ttf", nil];
    for (NSString *fn in files) {
        NSString *full = [resDir stringByAppendingPathComponent:fn];
        CGDataProviderRef dp = CGDataProviderCreateWithFilename([full UTF8String]);
        if (dp) {
            CGFontRef cgFont = CGFontCreateWithDataProvider(dp);
            if (cgFont) {
                CFErrorRef err = NULL;
                fnReg(cgFont, &err);
                if (err) CFRelease(err);
                CGFontRelease(cgFont);
            }
            CGDataProviderRelease(dp);
        }
    }
}

// ---------------------------------------------------------------------------
// Interactive PC Bash Terminal Overlay (triggered by ">_" in top bar)
// ---------------------------------------------------------------------------
- (void)buildTerminalOverlayIfNeeded {
    if (_termOverlay) return;
    registerBundledFontsOnce();
    CGRect b = self.view.bounds;
    CGFloat w = b.size.width;
    CGFloat h = b.size.height;
    UIColor *termBg = [UIColor colorWithRed:0.047f green:0.055f blue:0.075f alpha:1.0f];
    UIColor *hdrBg = [UIColor colorWithRed:0.078f green:0.092f blue:0.125f alpha:1.0f];
    UIColor *sepCol = [UIColor colorWithRed:0.14f green:0.17f blue:0.23f alpha:1.0f];

    _termBuffer = [[NSMutableString alloc] initWithCapacity:8192];
    _termHistory = [[NSMutableArray alloc] init];
    _termHistIdx = 0;

    _termOverlay = [[UIView alloc] initWithFrame:b];
    _termOverlay.backgroundColor = termBg;
    _termOverlay.opaque = YES;
    _termOverlay.hidden = YES;
    _termOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;

    // Clean macOS/Warp-style header bar
    UIView *hdr = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, 48)];
    hdr.backgroundColor = hdrBg;
    hdr.opaque = YES;
    [_termOverlay addSubview:hdr];

    // Subtle traffic-light status dots (red dot also closes!)
    UIColor *dotCols[3] = {
        [UIColor colorWithRed:0.95f green:0.35f blue:0.33f alpha:1.0f],
        [UIColor colorWithRed:0.96f green:0.74f blue:0.25f alpha:1.0f],
        [UIColor colorWithRed:0.28f green:0.82f blue:0.45f alpha:1.0f]
    };
    for (int d = 0; d < 3; d++) {
        UIView *dot = [[UIView alloc] initWithFrame:CGRectMake(18 + d * 20, 18, 12, 12)];
        dot.backgroundColor = dotCols[d];
        dot.layer.cornerRadius = 6.0f;
        [hdr addSubview:dot];
        [dot release];
    }

    UILabel *tLbl = [[UILabel alloc] initWithFrame:CGRectMake(88, 11, 280, 26)];
    tLbl.backgroundColor = hdrBg;
    tLbl.opaque = YES;
    tLbl.font = [UIFont fontWithName:@"Courier-Bold" size:16.0f] ?: [UIFont boldSystemFontOfSize:16.0f];
    tLbl.textColor = [UIColor colorWithRed:0.88f green:0.92f blue:0.97f alpha:1.0f];
    tLbl.text = @"PC Terminal — bash";
    [hdr addSubview:tLbl];
    [tLbl release];

    UIButton *ctrlCBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    ctrlCBtn.frame = CGRectMake(w - 290, 9, 84, 30);
    ctrlCBtn.backgroundColor = [UIColor colorWithRed:0.18f green:0.14f blue:0.12f alpha:1.0f];
    ctrlCBtn.layer.cornerRadius = 8.0f;
    ctrlCBtn.layer.borderWidth = 1.0f;
    ctrlCBtn.layer.borderColor = [UIColor colorWithRed:0.88f green:0.55f blue:0.22f alpha:1.0f].CGColor;
    ctrlCBtn.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
    [ctrlCBtn setTitle:@"Ctrl+C" forState:UIControlStateNormal];
    [ctrlCBtn setTitleColor:[UIColor colorWithRed:1.0f green:0.74f blue:0.38f alpha:1.0f] forState:UIControlStateNormal];
    [ctrlCBtn addTarget:self action:@selector(onTermCtrlC) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:ctrlCBtn];

    UIButton *clearBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    clearBtn.frame = CGRectMake(w - 198, 9, 82, 30);
    clearBtn.backgroundColor = [UIColor colorWithRed:0.13f green:0.16f blue:0.22f alpha:1.0f];
    clearBtn.layer.cornerRadius = 8.0f;
    clearBtn.layer.borderWidth = 1.0f;
    clearBtn.layer.borderColor = sepCol.CGColor;
    clearBtn.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
    [clearBtn setTitle:@"Clear" forState:UIControlStateNormal];
    [clearBtn setTitleColor:[UIColor colorWithRed:0.82f green:0.86f blue:0.93f alpha:1.0f] forState:UIControlStateNormal];
    [clearBtn addTarget:self action:@selector(onTermClear) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:clearBtn];

    UIButton *closeBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    closeBtn.frame = CGRectMake(w - 108, 9, 92, 30);
    closeBtn.backgroundColor = [UIColor colorWithRed:0.76f green:0.20f blue:0.22f alpha:1.0f];
    closeBtn.layer.cornerRadius = 8.0f;
    closeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
    [closeBtn setTitle:@"Close" forState:UIControlStateNormal];
    [closeBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [closeBtn addTarget:self action:@selector(onCloseTerminalOverlay) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:closeBtn];

    UIView *hdrSep = [[UIView alloc] initWithFrame:CGRectMake(0, 47, w, 1)];
    hdrSep.backgroundColor = sepCol;
    hdrSep.opaque = YES;
    [hdr addSubview:hdrSep];
    [hdrSep release];
    [hdr release];

    // Output console area with native 60 FPS CoreGraphics ANSI-color canvas (zero WebKit lag!)
    CGFloat barH = 92.0f; // 36px quick pills + 56px command input
    UIFont *termFont = [UIFont fontWithName:@"JetBrainsMonoNLNFM-Regular" size:11.5f]
        ?: [UIFont fontWithName:@"Courier" size:11.5f];

    _termScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(4, 50, w - 8, h - 50 - barH)];
    _termScroll.delaysContentTouches = NO;
    _termScroll.canCancelContentTouches = YES;
    _termScroll.backgroundColor = termBg;
    _termScroll.opaque = YES;
    [_termOverlay addSubview:_termScroll];
    [_termScroll release];

    _termCanvas = [[TerminalCanvasView alloc] initWithFrame:CGRectMake(0, 0, w - 8, h - 50 - barH)
                                                       font:termFont
                                                    bgColor:termBg];
    [_termScroll addSubview:_termCanvas];
    [_termCanvas release];

    // Bottom bar: quick shortcut pills + clean command input (slides smoothly above keyboard)
    _termInputBar = [[UIView alloc] initWithFrame:CGRectMake(0, h - barH, w, barH)];
    _termInputBar.backgroundColor = hdrBg;
    _termInputBar.opaque = YES;
    [_termOverlay addSubview:_termInputBar];
    [_termInputBar release];

    UIView *topSep = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, 1)];
    topSep.backgroundColor = sepCol;
    topSep.opaque = YES;
    [_termInputBar addSubview:topSep];
    [topSep release];

    // Row 1: Quick bash shortcut pills + History Up button
    NSArray *qCmds = [NSArray arrayWithObjects:@"ls -la", @"cd ..", @"df -h", @"free -h", @"uptime", @"ip -br a", nil];
    CGFloat qx = 14.0f;
    for (int i = 0; i < (int)[qCmds count]; i++) {
        NSString *qc = [qCmds objectAtIndex:i];
        CGFloat qw = 82.0f;
        UIButton *qb = [UIButton buttonWithType:UIButtonTypeCustom];
        qb.frame = CGRectMake(qx, 6, qw, 26);
        qb.tag = i;
        qb.backgroundColor = [UIColor colorWithRed:0.12f green:0.145f blue:0.20f alpha:1.0f];
        qb.layer.cornerRadius = 7.0f;
        qb.layer.borderWidth = 1.0f;
        qb.layer.borderColor = sepCol.CGColor;
        qb.titleLabel.font = [UIFont fontWithName:@"Courier-Bold" size:12.0f] ?: [UIFont boldSystemFontOfSize:12.0f];
        [qb setTitle:qc forState:UIControlStateNormal];
        [qb setTitleColor:[UIColor colorWithRed:0.75f green:0.84f blue:0.96f alpha:1.0f] forState:UIControlStateNormal];
        [qb addTarget:self action:@selector(onTermQuickCmdTap:) forControlEvents:UIControlEventTouchDown];
        [_termInputBar addSubview:qb];
        qx += qw + 8.0f;
    }

    UIButton *histBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    histBtn.frame = CGRectMake(w - 114, 6, 100, 26);
    histBtn.backgroundColor = [UIColor colorWithRed:0.14f green:0.17f blue:0.24f alpha:1.0f];
    histBtn.layer.cornerRadius = 7.0f;
    histBtn.layer.borderWidth = 1.0f;
    histBtn.layer.borderColor = sepCol.CGColor;
    histBtn.titleLabel.font = [UIFont boldSystemFontOfSize:11.0f];
    [histBtn setTitle:@"^ Previous" forState:UIControlStateNormal];
    [histBtn setTitleColor:[UIColor colorWithRed:0.78f green:0.84f blue:0.94f alpha:1.0f] forState:UIControlStateNormal];
    [histBtn addTarget:self action:@selector(onTermHistoryUp) forControlEvents:UIControlEventTouchDown];
    [_termInputBar addSubview:histBtn];

    // Row 2: Prompt + TextField + Send button
    UILabel *promptLbl = [[UILabel alloc] initWithFrame:CGRectMake(14, 44, 20, 36)];
    promptLbl.backgroundColor = hdrBg;
    promptLbl.opaque = YES;
    promptLbl.font = [UIFont fontWithName:@"Courier-Bold" size:19.0f] ?: [UIFont boldSystemFontOfSize:19.0f];
    promptLbl.textColor = [UIColor colorWithRed:0.30f green:0.88f blue:0.52f alpha:1.0f];
    promptLbl.text = @"$";
    [_termInputBar addSubview:promptLbl];
    [promptLbl release];

    _termField = [[UITextField alloc] initWithFrame:CGRectMake(38, 44, w - 162, 38)];
    _termField.backgroundColor = termBg;
    _termField.textColor = [UIColor whiteColor];
    _termField.font = [UIFont fontWithName:@"JetBrainsMonoNLNFM-Regular" size:14.0f]
        ?: [UIFont fontWithName:@"Courier" size:14.0f];
    _termField.borderStyle = UITextBorderStyleNone;
    _termField.layer.cornerRadius = 9.0f;
    _termField.layer.borderWidth = 1.5f;
    _termField.layer.borderColor = [UIColor colorWithRed:0.20f green:0.25f blue:0.35f alpha:1.0f].CGColor;
    _termField.contentVerticalAlignment = UIControlContentVerticalAlignmentCenter;
    UIView *padL = [[UIView alloc] initWithFrame:CGRectMake(0, 0, 12, 38)];
    _termField.leftView = padL;
    _termField.leftViewMode = UITextFieldViewModeAlways;
    [padL release];
    _termField.autocorrectionType = UITextAutocorrectionTypeNo;
    _termField.autocapitalizationType = UITextAutocapitalizationTypeNone;
    _termField.returnKeyType = UIReturnKeySend;
    _termField.placeholder = @"Commande bash...";
    _termField.delegate = self;
    [_termInputBar addSubview:_termField];
    [_termField release];

    UIButton *sendBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    sendBtn.frame = CGRectMake(w - 114, 44, 100, 38);
    sendBtn.backgroundColor = [UIColor colorWithRed:0.18f green:0.48f blue:0.94f alpha:1.0f];
    sendBtn.layer.cornerRadius = 9.0f;
    sendBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.0f];
    [sendBtn setTitle:@"Send" forState:UIControlStateNormal];
    [sendBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [sendBtn addTarget:self action:@selector(onTermSendTap) forControlEvents:UIControlEventTouchDown];
    [_termInputBar addSubview:sendBtn];

    [self.view addSubview:_termOverlay];
    [_termOverlay release];

    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onKeyboardWillShow:) name:UIKeyboardWillShowNotification object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onKeyboardWillHide:) name:UIKeyboardWillHideNotification object:nil];
}

- (void)onTermQuickCmdTap:(UIButton *)sender {
    NSString *cmd = [sender titleForState:UIControlStateNormal];
    if (!cmd || [cmd length] == 0) return;
    NSString *line = [cmd stringByAppendingString:@"\n"];
    NSData *d = [line dataUsingEncoding:NSUTF8StringEncoding];
    if ([d length] > 0) {
        [self sendFrameType:MSG_TERM_IN payload:[d bytes] length:(uint32_t)[d length]];
    }
}

- (void)onTermHistoryUp {
    if ([_termHistory count] == 0) return;
    if (_termHistIdx > 0) _termHistIdx--;
    _termField.text = [_termHistory objectAtIndex:_termHistIdx];
}

- (void)onOpenTerminalOverlay {
    [self onCloseScreenDash];
    [self buildTerminalOverlayIfNeeded];
    _termOverlay.hidden = NO;
    [self.view bringSubviewToFront:_termOverlay];
    uint8_t zero = 0;
    [self sendFrameType:MSG_TERM_IN payload:&zero length:1];
    [_termField becomeFirstResponder];
}

- (void)onCloseTerminalOverlay {
    [_termField resignFirstResponder];
    _termOverlay.hidden = YES;
}

- (void)onTermClear {
    [_termBuffer setString:@""];
    CGFloat h = [_termCanvas setEncodedText:@"" minHeight:_termScroll.bounds.size.height];
    _termScroll.contentSize = CGSizeMake(_termScroll.bounds.size.width, h);
    uint8_t ff = 0x0C;
    [self sendFrameType:MSG_TERM_IN payload:&ff length:1];
}

- (void)onTermCtrlC {
    uint8_t etx = 0x03;
    [self sendFrameType:MSG_TERM_IN payload:&etx length:1];
}

- (void)onTermSendTap {
    NSString *cmd = _termField.text ?: @"";
    if ([cmd length] > 0) {
        [_termHistory addObject:cmd];
        if ([_termHistory count] > 30) [_termHistory removeObjectAtIndex:0];
        _termHistIdx = [_termHistory count];
    }
    NSString *line = [cmd stringByAppendingString:@"\n"];
    NSData *d = [line dataUsingEncoding:NSUTF8StringEncoding];
    if ([d length] > 0) {
        [self sendFrameType:MSG_TERM_IN payload:[d bytes] length:(uint32_t)[d length]];
    }
    _termField.text = @"";
}

- (BOOL)textFieldShouldReturn:(UITextField *)textField {
    if (textField == _termField) {
        [self onTermSendTap];
        return NO;
    }
    if (textField == _agyInputField) {
        [self onAgySendTap];
        return NO;
    }
    if (textField == _scrKeyField) {
        const char nl = '\n';
        [self sendFrameType:MSG_SCREEN_KEY payload:&nl length:1];
        return NO;
    }
    return YES;
}

- (BOOL)textField:(UITextField *)textField shouldChangeCharactersInRange:(NSRange)range replacementString:(NSString *)string {
    if (textField == _scrKeyField) {
        if ([string length] == 0 && range.length > 0) {
            const char bs = '\b';
            [self sendFrameType:MSG_SCREEN_KEY payload:&bs length:1];
        } else if ([string length] > 0) {
            NSData *d = [string dataUsingEncoding:NSUTF8StringEncoding];
            if (d && [d length] > 0) {
                [self sendFrameType:MSG_SCREEN_KEY payload:[d bytes] length:(uint32_t)[d length]];
            }
        }
        textField.text = @" ";
        return NO;
    }
    return YES;
}

- (void)scrollTermToBottomFast {
    CGFloat maxY = _termScroll.contentSize.height - _termScroll.bounds.size.height;
    if (maxY > 0.0f) {
        [_termScroll setContentOffset:CGPointMake(0.0f, maxY) animated:NO];
    } else if (_termScroll.contentOffset.y != 0.0f) {
        [_termScroll setContentOffset:CGPointZero animated:NO];
    }
}

- (void)appendTerminalText:(NSString *)chunk {
    if (!chunk || [chunk length] == 0) return;
    [self buildTerminalOverlayIfNeeded];
    if ([chunk hasPrefix:@"\f"]) {
        [_termBuffer setString:[chunk substringFromIndex:1]];
    } else {
        [_termBuffer appendString:chunk];
        if ([_termBuffer length] > 16384) {
            [_termBuffer deleteCharactersInRange:NSMakeRange(0, [_termBuffer length] - 12288)];
        }
    }
    CGFloat ch = [_termCanvas setEncodedText:_termBuffer minHeight:_termScroll.bounds.size.height];
    _termScroll.contentSize = CGSizeMake(_termScroll.bounds.size.width, ch);
    [self scrollTermToBottomFast];
}

- (void)onKeyboardWillShow:(NSNotification *)note {
    NSDictionary *ui = [note userInfo];
    CGRect kb = [[ui objectForKey:UIKeyboardFrameEndUserInfoKey] CGRectValue];
    NSTimeInterval dur = [[ui objectForKey:UIKeyboardAnimationDurationUserInfoKey] doubleValue];
    if (dur <= 0.0) dur = 0.22;
    CGRect kbLocal = [self.view convertRect:kb fromView:nil];
    CGFloat kbH = kbLocal.size.height;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;

    if (_agyOverlay && !_agyOverlay.hidden && _agyRightCard) {
        CGFloat py = 72.0f;
        CGFloat leftW = _agySidebarCollapsed ? 40.0f : 344.0f;
        CGFloat rightX = 18.0f + leftW + 12.0f;
        CGFloat rightW = w - rightX - 18.0f;
        CGFloat newH = h - py - kbH - 8.0f;
        if (newH < 180.0f) newH = 180.0f;
        [UIView animateWithDuration:dur
                              delay:0.0
                            options:UIViewAnimationOptionBeginFromCurrentState | UIViewAnimationOptionCurveEaseOut
                         animations:^{
            _agyRightCard.frame = CGRectMake(rightX, py, rightW, newH);
            _agyLogHdr.frame = CGRectMake(16, 12, rightW - 32, 24);
            _agyWebView.frame = CGRectMake(10, 42, rightW - 20, newH - 42.0f - 58.0f);
            _agyInputBar.frame = CGRectMake(10, newH - 52.0f, rightW - 20, 44.0f);
            _agyInputField.frame = CGRectMake(0, 3, rightW - 20 - 92.0f, 38.0f);
            _agySendBtn.frame = CGRectMake(rightW - 20 - 84.0f, 3, 84.0f, 38.0f);
        } completion:nil];
        return;
    }

    if (!_termOverlay || _termOverlay.hidden) return;
    CGFloat barH = 92.0f;
    CGFloat barY = h - kbH - barH;
    if (barY < 100.0f) barY = 100.0f;
    [UIView animateWithDuration:dur
                          delay:0.0
                        options:UIViewAnimationOptionBeginFromCurrentState | UIViewAnimationOptionCurveEaseOut
                     animations:^{
        _termInputBar.frame = CGRectMake(0, barY, w, barH);
        _termScroll.frame = CGRectMake(4, 50, w - 8, barY - 52.0f);
    } completion:^(BOOL finished) {
        [self scrollTermToBottomFast];
    }];
}

- (void)onKeyboardWillHide:(NSNotification *)note {
    NSDictionary *ui = [note userInfo];
    NSTimeInterval dur = [[ui objectForKey:UIKeyboardAnimationDurationUserInfoKey] doubleValue];
    if (dur <= 0.0) dur = 0.20;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;

    if (_agyOverlay && !_agyOverlay.hidden && _agyRightCard) {
        CGFloat py = 72.0f;
        CGFloat ph = h - py - 18.0f;
        CGFloat leftW = _agySidebarCollapsed ? 40.0f : 344.0f;
        CGFloat rightX = 18.0f + leftW + 12.0f;
        CGFloat rightW = w - rightX - 18.0f;
        [UIView animateWithDuration:dur
                              delay:0.0
                            options:UIViewAnimationOptionBeginFromCurrentState | UIViewAnimationOptionCurveEaseOut
                         animations:^{
            _agyRightCard.frame = CGRectMake(rightX, py, rightW, ph);
            _agyLogHdr.frame = CGRectMake(16, 12, rightW - 32, 24);
            _agyWebView.frame = CGRectMake(10, 42, rightW - 20, ph - 42.0f - 58.0f);
            _agyInputBar.frame = CGRectMake(10, ph - 52.0f, rightW - 20, 44.0f);
            _agyInputField.frame = CGRectMake(0, 3, rightW - 20 - 92.0f, 38.0f);
            _agySendBtn.frame = CGRectMake(rightW - 20 - 84.0f, 3, 84.0f, 38.0f);
        } completion:nil];
    }

    if (!_termOverlay) return;
    CGFloat barH = 92.0f;
    [UIView animateWithDuration:dur
                          delay:0.0
                        options:UIViewAnimationOptionBeginFromCurrentState | UIViewAnimationOptionCurveEaseOut
                     animations:^{
        _termInputBar.frame = CGRectMake(0, h - barH, w, barH);
        _termScroll.frame = CGRectMake(4, 50, w - 8, h - 50.0f - barH);
    } completion:nil];
}

// ---------------------------------------------------------------------------
// Clipboard Manager Modal (Centered 60 FPS — Last 5 PC Ctrl+C + Copy / Paste)
// ---------------------------------------------------------------------------
- (void)buildClipboardPanelIfNeeded {
    if (_clipBackdrop) return;
    CGRect b = self.view.bounds;
    CGFloat w = b.size.width;
    CGFloat h = b.size.height;

    _clipBackdrop = [[UIView alloc] initWithFrame:b];
    _clipBackdrop.backgroundColor = [UIColor colorWithWhite:0.0f alpha:0.65f];
    _clipBackdrop.hidden = YES;
    _clipBackdrop.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;

    UIButton *dismissBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    dismissBtn.frame = b;
    dismissBtn.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [dismissBtn addTarget:self action:@selector(onCloseClipboardPanel) forControlEvents:UIControlEventTouchDown];
    [_clipBackdrop addSubview:dismissBtn];

    CGFloat pw = 680.0f, ph = 468.0f;
    _clipPanel = [[UIView alloc] initWithFrame:CGRectMake(floorf((w - pw) / 2.0f), h - ph - 14.0f, pw, ph)];
    _clipPanel.backgroundColor = [UIColor colorWithRed:0.067f green:0.080f blue:0.112f alpha:1.0f];
    _clipPanel.opaque = YES;
    _clipPanel.layer.borderWidth = 1.5f;
    _clipPanel.layer.borderColor = [UIColor colorWithRed:0.22f green:0.55f blue:0.95f alpha:0.85f].CGColor;
    [_clipBackdrop addSubview:_clipPanel];

    _clipListView = [[UIView alloc] initWithFrame:CGRectMake(14, 12, pw - 28, ph - 68)];
    _clipListView.backgroundColor = _clipPanel.backgroundColor;
    _clipListView.opaque = YES;
    [_clipPanel addSubview:_clipListView];
    [_clipListView release];

    UIView *sep = [[UIView alloc] initWithFrame:CGRectMake(14, ph - 52, pw - 28, 1)];
    sep.backgroundColor = [UIColor colorWithRed:0.15f green:0.19f blue:0.27f alpha:1.0f];
    sep.opaque = YES;
    [_clipPanel addSubview:sep];
    [sep release];

    UILabel *hdr = [[UILabel alloc] initWithFrame:CGRectMake(18, ph - 40, 330, 26)];
    hdr.backgroundColor = _clipPanel.backgroundColor;
    hdr.opaque = YES;
    hdr.font = [UIFont boldSystemFontOfSize:16.0f];
    hdr.textColor = [UIColor whiteColor];
    hdr.text = @"Clipboard — Last 5 Ctrl+C";
    [_clipPanel addSubview:hdr];
    [hdr release];

    _clipFeedbackLbl = [[UILabel alloc] initWithFrame:CGRectMake(pw - 266, ph - 39, 86, 24)];
    _clipFeedbackLbl.backgroundColor = _clipPanel.backgroundColor;
    _clipFeedbackLbl.opaque = YES;
    _clipFeedbackLbl.textAlignment = NSTextAlignmentRight;
    _clipFeedbackLbl.font = [UIFont boldSystemFontOfSize:13.0f];
    _clipFeedbackLbl.textColor = [UIColor colorWithRed:0.29f green:0.87f blue:0.50f alpha:1.0f];
    _clipFeedbackLbl.text = @"";
    [_clipPanel addSubview:_clipFeedbackLbl];
    [_clipFeedbackLbl release];

    UIButton *clearBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    clearBtn.frame = CGRectMake(pw - 170, ph - 44, 72, 34);
    clearBtn.backgroundColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.25f alpha:1.0f];
    clearBtn.layer.cornerRadius = 8.0f;
    clearBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [clearBtn setTitle:@"Clear" forState:UIControlStateNormal];
    [clearBtn setTitleColor:[UIColor colorWithRed:0.80f green:0.85f blue:0.95f alpha:1.0f] forState:UIControlStateNormal];
    [clearBtn addTarget:self action:@selector(onClearClipboardHistory) forControlEvents:UIControlEventTouchDown];
    [_clipPanel addSubview:clearBtn];

    UIButton *closeBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    closeBtn.frame = CGRectMake(pw - 90, ph - 44, 76, 34);
    closeBtn.backgroundColor = [UIColor colorWithRed:0.20f green:0.46f blue:0.88f alpha:1.0f];
    closeBtn.layer.cornerRadius = 8.0f;
    closeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [closeBtn setTitle:@"Close" forState:UIControlStateNormal];
    [closeBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [closeBtn addTarget:self action:@selector(onCloseClipboardPanel) forControlEvents:UIControlEventTouchDown];
    [_clipPanel addSubview:closeBtn];

    [_clipPanel release];
    [self.view addSubview:_clipBackdrop];
    [_clipBackdrop release];
}

- (void)rebuildClipboardListUI {
    if (!_clipListView) return;
    for (UIView *sv in [[_clipListView subviews] copy]) {
        [sv removeFromSuperview];
        [sv release];
    }
    CGFloat lw = _clipListView.bounds.size.width;
    NSInteger n = (NSInteger)[_clipboardItems count];
    if (n == 0) {
        UILabel *empty = [[UILabel alloc] initWithFrame:CGRectMake(20, 150, lw - 40, 52)];
        empty.backgroundColor = _clipListView.backgroundColor;
        empty.opaque = YES;
        empty.numberOfLines = 2;
        empty.textAlignment = NSTextAlignmentCenter;
        empty.font = [UIFont systemFontOfSize:15.0f];
        empty.textColor = [UIColor colorWithRed:0.55f green:0.60f blue:0.70f alpha:1.0f];
        empty.text = @"No Ctrl+C recorded.\nCopy text on your PC to see it here.";
        [_clipListView addSubview:empty];
        [empty release];
        return;
    }

    // 100% opaque flat rows (zero cornerRadius/clipsToBounds masking -> instant 60 FPS!)
    UIColor *rowBg = [UIColor colorWithRed:0.095f green:0.112f blue:0.155f alpha:1.0f];
    UIColor *altBg = [UIColor colorWithRed:0.080f green:0.094f blue:0.132f alpha:1.0f];
    UIColor *activeBg = [UIColor colorWithRed:0.10f green:0.165f blue:0.265f alpha:1.0f];
    UIColor *sepBg = [UIColor colorWithRed:0.14f green:0.17f blue:0.24f alpha:1.0f];
    CGFloat rowH = 78.0f;

    for (NSInteger i = 0; i < n && i < 5; i++) {
        NSString *raw = [_clipboardItems objectAtIndex:i];
        NSString *preview = [[raw stringByReplacingOccurrencesOfString:@"\r" withString:@" "]
                             stringByReplacingOccurrencesOfString:@"\n" withString:@"  "];
        BOOL isUrl = ([raw hasPrefix:@"http://"] || [raw hasPrefix:@"https://"]);
        BOOL isCode = (!isUrl && ([raw rangeOfString:@"\n"].location != NSNotFound || [raw rangeOfString:@"/"].location != NSNotFound || [raw rangeOfString:@"="].location != NSNotFound));
        NSString *tagTxt = isUrl ? @"URL" : (isCode ? @"CODE" : @"TEXT");
        NSString *metaTxt = [NSString stringWithFormat:@"#%d  ·  %@  ·  %d chars", (int)(i + 1), tagTxt, (int)[raw length]];

        UIView *row = [[UIView alloc] initWithFrame:CGRectMake(0, i * rowH, lw, rowH)];
        row.backgroundColor = (i == 0) ? activeBg : ((i % 2 == 0) ? rowBg : altBg);
        row.opaque = YES;

        if (i == 0) {
            UIView *bar = [[UIView alloc] initWithFrame:CGRectMake(0, 0, 4, rowH)];
            bar.backgroundColor = [UIColor colorWithRed:0.22f green:0.62f blue:0.98f alpha:1.0f];
            bar.opaque = YES;
            [row addSubview:bar];
            [bar release];
        }

        // Main clickable area -> Copy to PC clipboard
        UIButton *copyArea = [UIButton buttonWithType:UIButtonTypeCustom];
        copyArea.frame = CGRectMake(6, 0, lw - 96, rowH);
        copyArea.tag = i;
        copyArea.backgroundColor = row.backgroundColor;
        copyArea.opaque = YES;
        [copyArea addTarget:self action:@selector(onTapClipboardItem:) forControlEvents:UIControlEventTouchUpInside];
        [row addSubview:copyArea];

        UILabel *meta = [[UILabel alloc] initWithFrame:CGRectMake(10, 7, lw - 110, 16)];
        meta.backgroundColor = row.backgroundColor;
        meta.opaque = YES;
        meta.font = [UIFont boldSystemFontOfSize:11.0f];
        meta.textColor = (i == 0)
            ? [UIColor colorWithRed:0.45f green:0.78f blue:1.0f alpha:1.0f]
            : [UIColor colorWithRed:0.52f green:0.58f blue:0.68f alpha:1.0f];
        meta.text = metaTxt;
        meta.userInteractionEnabled = NO;
        [copyArea addSubview:meta];
        [meta release];

        UILabel *txt = [[UILabel alloc] initWithFrame:CGRectMake(10, 25, lw - 110, 46)];
        txt.backgroundColor = row.backgroundColor;
        txt.opaque = YES;
        txt.numberOfLines = 2;
        txt.lineBreakMode = NSLineBreakByTruncatingTail;
        txt.font = (isUrl || isCode)
            ? ([UIFont fontWithName:@"Courier" size:13.0f] ?: [UIFont systemFontOfSize:13.0f])
            : [UIFont systemFontOfSize:14.0f];
        txt.textColor = [UIColor colorWithRed:0.94f green:0.96f blue:0.99f alpha:1.0f];
        txt.text = preview;
        txt.userInteractionEnabled = NO;
        [copyArea addSubview:txt];
        [txt release];

        // Right "Coller" button -> copies + triggers Ctrl+V on PC!
        UIButton *pasteBtn = [UIButton buttonWithType:UIButtonTypeCustom];
        pasteBtn.frame = CGRectMake(lw - 82, 20, 72, 38);
        pasteBtn.tag = i;
        pasteBtn.backgroundColor = [UIColor colorWithRed:0.16f green:0.22f blue:0.33f alpha:1.0f];
        pasteBtn.layer.cornerRadius = 8.0f;
        pasteBtn.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
        [pasteBtn setTitle:@"Paste" forState:UIControlStateNormal];
        [pasteBtn setTitleColor:[UIColor colorWithRed:0.76f green:0.88f blue:1.0f alpha:1.0f] forState:UIControlStateNormal];
        [pasteBtn addTarget:self action:@selector(onTapClipboardPaste:) forControlEvents:UIControlEventTouchUpInside];
        [row addSubview:pasteBtn];

        UIView *rSep = [[UIView alloc] initWithFrame:CGRectMake(14, rowH - 1, lw - 14, 1)];
        rSep.backgroundColor = sepBg;
        rSep.opaque = YES;
        [row addSubview:rSep];
        [rSep release];

        [_clipListView addSubview:row];
        [row release];
    }
}

- (void)onToggleClipboardPanel {
    [self buildClipboardPanelIfNeeded];
    if (!_clipBackdrop.hidden) {
        _clipBackdrop.hidden = YES;
        return;
    }
    _clipFeedbackLbl.text = @"";
    [self rebuildClipboardListUI];
    _clipBackdrop.hidden = NO;
    [self.view bringSubviewToFront:_clipBackdrop];
}

- (void)onCloseClipboardPanel {
    _clipBackdrop.hidden = YES;
}

- (void)onClearClipboardHistory {
    uint8_t msg[2] = {0xFF, 0};
    [self sendFrameType:MSG_CLIPBOARD_SELECT payload:msg length:2];
    _clipFeedbackLbl.text = @"Cleared!";
}

- (void)onTapClipboardItem:(UIButton *)sender {
    uint8_t msg[2] = {(uint8_t)sender.tag, 0};
    [self sendFrameType:MSG_CLIPBOARD_SELECT payload:msg length:2];
    _clipFeedbackLbl.text = @"Copied!";
}

- (void)onTapClipboardPaste:(UIButton *)sender {
    uint8_t msg[2] = {(uint8_t)sender.tag, 1};
    [self sendFrameType:MSG_CLIPBOARD_SELECT payload:msg length:2];
    _clipFeedbackLbl.text = @"Pasted!";
}

// ---------------------------------------------------------------------------
// Cider Queue ("A suivre / Next Songs") Interactive Overlay
// ---------------------------------------------------------------------------
- (void)buildCiderQueuePanelIfNeeded {
    if (_queueBackdrop) return;
    CGRect b = self.view.bounds;
    CGFloat w = b.size.width;
    CGFloat h = b.size.height;

    _queueBackdrop = [[UIView alloc] initWithFrame:b];
    _queueBackdrop.backgroundColor = [UIColor colorWithWhite:0.0f alpha:0.65f];
    _queueBackdrop.hidden = YES;
    _queueBackdrop.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;

    UIButton *dismissBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    dismissBtn.frame = b;
    dismissBtn.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [dismissBtn addTarget:self action:@selector(onCloseCiderQueue) forControlEvents:UIControlEventTouchDown];
    [_queueBackdrop addSubview:dismissBtn];

    CGFloat pw = 820.0f, ph = 600.0f;
    _queuePanel = [[UIView alloc] initWithFrame:CGRectMake(floorf((w - pw) / 2.0f), floorf((h - ph) / 2.0f), pw, ph)];
    _queuePanel.backgroundColor = [UIColor colorWithRed:0.07f green:0.082f blue:0.115f alpha:1.0f];
    _queuePanel.opaque = YES;
    _queuePanel.layer.borderWidth = 1.5f;
    _queuePanel.layer.borderColor = [UIColor colorWithRed:0.98f green:0.18f blue:0.28f alpha:0.85f].CGColor;
    [_queueBackdrop addSubview:_queuePanel];

    _queueScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(14, 12, pw - 28, ph - 74)];
    _queueScroll.delaysContentTouches = NO;
    _queueScroll.canCancelContentTouches = YES;
    _queueScroll.backgroundColor = _queuePanel.backgroundColor;
    _queueScroll.opaque = YES;
    [_queuePanel addSubview:_queueScroll];
    [_queueScroll release];

    UIView *sep = [[UIView alloc] initWithFrame:CGRectMake(14, ph - 58, pw - 28, 1)];
    sep.backgroundColor = [UIColor colorWithRed:0.16f green:0.19f blue:0.27f alpha:1.0f];
    sep.opaque = YES;
    [_queuePanel addSubview:sep];
    [sep release];

    _queueTitleLbl = [[UILabel alloc] initWithFrame:CGRectMake(18, ph - 44, 480, 28)];
    _queueTitleLbl.backgroundColor = _queuePanel.backgroundColor;
    _queueTitleLbl.opaque = YES;
    _queueTitleLbl.font = [UIFont boldSystemFontOfSize:18.0f];
    _queueTitleLbl.textColor = [UIColor whiteColor];
    _queueTitleLbl.text = @"Cider — Up Next";
    [_queuePanel addSubview:_queueTitleLbl];
    [_queueTitleLbl release];

    UIButton *refBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    refBtn.frame = CGRectMake(pw - 208, ph - 48, 102, 38);
    refBtn.backgroundColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.25f alpha:1.0f];
    refBtn.layer.cornerRadius = 8.0f;
    refBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.5f];
    [refBtn setTitle:@"Refresh" forState:UIControlStateNormal];
    [refBtn setTitleColor:[UIColor colorWithRed:0.78f green:0.85f blue:0.96f alpha:1.0f] forState:UIControlStateNormal];
    [refBtn addTarget:self action:@selector(onRefreshCiderQueue) forControlEvents:UIControlEventTouchDown];
    [_queuePanel addSubview:refBtn];

    UIButton *closeBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    closeBtn.frame = CGRectMake(pw - 96, ph - 48, 82, 38);
    closeBtn.backgroundColor = [UIColor colorWithRed:0.85f green:0.16f blue:0.26f alpha:1.0f];
    closeBtn.layer.cornerRadius = 8.0f;
    closeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.5f];
    [closeBtn setTitle:@"Close" forState:UIControlStateNormal];
    [closeBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [closeBtn addTarget:self action:@selector(onCloseCiderQueue) forControlEvents:UIControlEventTouchDown];
    [_queuePanel addSubview:closeBtn];

    [_queuePanel release];
    [self.view addSubview:_queueBackdrop];
    [_queueBackdrop release];
}

- (void)showCiderQueueData:(NSDictionary *)data {
    [self buildCiderQueuePanelIfNeeded];
    NSArray *items = [data objectForKey:@"items"];
    if (![items isKindOfClass:[NSArray class]]) items = [NSArray array];
    [_ciderQueueItems release];
    _ciderQueueItems = [items retain];

    NSInteger total = [[data objectForKey:@"total"] integerValue];
    BOOL online = [[data objectForKey:@"online"] boolValue];
    if (!online) {
        _queueTitleLbl.text = @"Cider — Offline";
    } else if (total > 0) {
        _queueTitleLbl.text = [NSString stringWithFormat:@"Cider — Up Next (%d tracks)", (int)total];
    } else {
        _queueTitleLbl.text = @"Cider — Up Next";
    }

    for (UIView *sv in [[_queueScroll subviews] copy]) {
        [sv removeFromSuperview];
        [sv release];
    }
    if (!_queueArtViews) _queueArtViews = [[NSMutableDictionary alloc] init];
    [_queueArtViews removeAllObjects];

    CGFloat lw = _queueScroll.bounds.size.width;
    NSInteger n = (NSInteger)[_ciderQueueItems count];
    if (n == 0) {
        UILabel *empty = [[UILabel alloc] initWithFrame:CGRectMake(10, 180, lw - 20, 44)];
        empty.backgroundColor = _queueScroll.backgroundColor;
        empty.opaque = YES;
        empty.numberOfLines = 2;
        empty.textAlignment = NSTextAlignmentCenter;
        empty.font = [UIFont systemFontOfSize:14.0f];
        empty.textColor = [UIColor colorWithRed:0.55f green:0.60f blue:0.70f alpha:1.0f];
        empty.text = online ? @"No songs in queue." : @"Launch Cider on your PC to see the queue.";
        [_queueScroll addSubview:empty];
        [empty release];
        _queueScroll.contentSize = CGSizeMake(lw, _queueScroll.bounds.size.height);
    } else {
        // 100% opaque flat rows (zero cornerRadius/clipsToBounds offscreen masking -> locked 60 FPS on Apple A4!)
        UIColor *rowBg = [UIColor colorWithRed:0.095f green:0.112f blue:0.155f alpha:1.0f];
        UIColor *altBg = [UIColor colorWithRed:0.080f green:0.094f blue:0.132f alpha:1.0f];
        UIColor *curBg = [UIColor colorWithRed:0.22f green:0.085f blue:0.135f alpha:1.0f];
        UIColor *artBg = [UIColor colorWithRed:0.15f green:0.18f blue:0.25f alpha:1.0f];
        UIColor *sepBg = [UIColor colorWithRed:0.14f green:0.17f blue:0.23f alpha:1.0f];
        CGFloat rowH = 82.0f;
        for (NSInteger i = 0; i < n; i++) {
            NSDictionary *it = [_ciderQueueItems objectAtIndex:i];
            NSInteger qIdx = [[it objectForKey:@"index"] integerValue];
            NSString *title = [it objectForKey:@"title"] ?: @"Untitled";
            NSString *artist = [it objectForKey:@"artist"] ?: @"";
            NSString *dur = [it objectForKey:@"duration"] ?: @"";
            NSString *artKey = [it objectForKey:@"artKey"] ?: @"";
            BOOL isCur = [[it objectForKey:@"current"] boolValue];

            UIButton *row = [UIButton buttonWithType:UIButtonTypeCustom];
            row.frame = CGRectMake(0, i * rowH, lw, rowH);
            row.tag = qIdx;
            row.backgroundColor = isCur ? curBg : ((i % 2 == 0) ? rowBg : altBg);
            row.opaque = YES;
            [row addTarget:self action:@selector(onTapCiderQueueTrack:) forControlEvents:UIControlEventTouchUpInside];

            if (isCur) {
                UIView *bar = [[UIView alloc] initWithFrame:CGRectMake(0, 0, 5, rowH)];
                bar.backgroundColor = [UIColor colorWithRed:0.98f green:0.18f blue:0.28f alpha:1.0f];
                bar.opaque = YES;
                bar.userInteractionEnabled = NO;
                [row addSubview:bar];
                [bar release];
            }

            // Crisp 64x64 opaque album cover (updated live without rebuilding list!)
            UIImageView *artView = [[UIImageView alloc] initWithFrame:CGRectMake(14, 9, 64, 64)];
            artView.backgroundColor = artBg;
            artView.opaque = YES;
            artView.contentMode = UIViewContentModeScaleAspectFill;
            artView.userInteractionEnabled = NO;
            if ([artKey length] > 0) {
                NSString *fullKey = [@"cqart:" stringByAppendingString:artKey];
                UIImage *cachedImg = [_assetImages objectForKey:fullKey];
                if (cachedImg) artView.image = cachedImg;
                NSMutableArray *arr = [_queueArtViews objectForKey:fullKey];
                if (!arr) {
                    arr = [NSMutableArray array];
                    [_queueArtViews setObject:arr forKey:fullKey];
                }
                [arr addObject:artView];
            }
            [row addSubview:artView];
            [artView release];

            UILabel *tLbl = [[UILabel alloc] initWithFrame:CGRectMake(90, 14, lw - 178, 28)];
            tLbl.backgroundColor = row.backgroundColor;
            tLbl.opaque = YES;
            tLbl.font = [UIFont boldSystemFontOfSize:18.5f];
            tLbl.textColor = isCur ? [UIColor colorWithRed:1.0f green:0.62f blue:0.68f alpha:1.0f] : [UIColor whiteColor];
            tLbl.text = title;
            tLbl.userInteractionEnabled = NO;
            [row addSubview:tLbl];
            [tLbl release];

            UILabel *aLbl = [[UILabel alloc] initWithFrame:CGRectMake(90, 44, lw - 178, 24)];
            aLbl.backgroundColor = row.backgroundColor;
            aLbl.opaque = YES;
            aLbl.font = [UIFont systemFontOfSize:15.0f];
            aLbl.textColor = [UIColor colorWithRed:0.65f green:0.70f blue:0.80f alpha:1.0f];
            aLbl.text = artist;
            aLbl.userInteractionEnabled = NO;
            [row addSubview:aLbl];
            [aLbl release];

            UILabel *dLbl = [[UILabel alloc] initWithFrame:CGRectMake(lw - 82, 28, 68, 26)];
            dLbl.backgroundColor = row.backgroundColor;
            dLbl.opaque = YES;
            dLbl.textAlignment = NSTextAlignmentRight;
            dLbl.font = [UIFont boldSystemFontOfSize:15.0f];
            dLbl.textColor = [UIColor colorWithRed:0.58f green:0.64f blue:0.74f alpha:1.0f];
            dLbl.text = isCur ? @"PLAY" : dur;
            dLbl.userInteractionEnabled = NO;
            [row addSubview:dLbl];
            [dLbl release];

            UIView *rSep = [[UIView alloc] initWithFrame:CGRectMake(90, rowH - 1, lw - 90, 1)];
            rSep.backgroundColor = sepBg;
            rSep.opaque = YES;
            rSep.userInteractionEnabled = NO;
            [row addSubview:rSep];
            [rSep release];

            [_queueScroll addSubview:row];
        }
        _queueScroll.contentSize = CGSizeMake(lw, n * rowH);
    }

    _queueBackdrop.hidden = NO;
    [self.view bringSubviewToFront:_queueBackdrop];
}

- (void)onCloseCiderQueue {
    _queueBackdrop.hidden = YES;
}

- (void)onRefreshCiderQueue {
    uint32_t v = htonl(0xFFFFFFFFU);
    [self sendFrameType:MSG_CIDER_JUMP payload:&v length:4];
}

- (void)onTapCiderQueueTrack:(UIButton *)sender {
    uint32_t v = htonl((uint32_t)sender.tag);
    [self sendFrameType:MSG_CIDER_JUMP payload:&v length:4];
}

// ---------------------------------------------------------------------------
// Mixeur View (Left: Per-App PipeWire + Shure MV6 | Right: Discord Voice Users)
// ---------------------------------------------------------------------------
- (void)buildMixerSkeletonInRect:(CGRect)area {
    UIColor *panelBg = [UIColor colorWithRed:0.086f green:0.100f blue:0.132f alpha:1.0f];
    CGFloat pad = 16.0f;
    CGFloat gap = 16.0f;
    CGFloat colW = floorf((area.size.width - pad * 2.0f - gap) / 2.0f);
    CGFloat colH = area.size.height - pad * 2.0f;

    // Left Column: Applications
    UIView *leftBox = [[UIView alloc] initWithFrame:CGRectMake(pad, pad, colW, colH)];
    leftBox.backgroundColor = panelBg;
    leftBox.opaque = YES;
    leftBox.layer.cornerRadius = 16.0f;
    leftBox.layer.borderWidth = 1.5f;
    leftBox.layer.borderColor = [UIColor colorWithRed:0.20f green:0.24f blue:0.32f alpha:1.0f].CGColor;
    [_mixerView addSubview:leftBox];
    [leftBox release];

    UILabel *lTitle = [[UILabel alloc] initWithFrame:CGRectMake(16, 12, colW - 32, 26)];
    lTitle.backgroundColor = panelBg;
    lTitle.opaque = YES;
    lTitle.font = [UIFont boldSystemFontOfSize:15.0f];
    lTitle.textColor = [UIColor whiteColor];
    lTitle.text = @"Applications";
    [leftBox addSubview:lTitle];
    [lTitle release];

    _appsScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(12, 46, colW - 24, colH - 58)];
    _appsScroll.backgroundColor = panelBg;
    _appsScroll.opaque = YES;
    _appsScroll.delaysContentTouches = NO;
    _appsScroll.canCancelContentTouches = YES;
    [leftBox addSubview:_appsScroll];
    [_appsScroll release];

    // Right Column: Discord Voice Participants
    UIView *rightBox = [[UIView alloc] initWithFrame:CGRectMake(pad + colW + gap, pad, colW, colH)];
    rightBox.backgroundColor = panelBg;
    rightBox.opaque = YES;
    rightBox.layer.cornerRadius = 16.0f;
    rightBox.layer.borderWidth = 1.5f;
    rightBox.layer.borderColor = [UIColor colorWithRed:0.30f green:0.26f blue:0.55f alpha:1.0f].CGColor;
    [_mixerView addSubview:rightBox];
    [rightBox release];

    _discordHeaderLbl = [[UILabel alloc] initWithFrame:CGRectMake(16, 12, colW - 32, 26)];
    _discordHeaderLbl.backgroundColor = panelBg;
    _discordHeaderLbl.opaque = YES;
    _discordHeaderLbl.font = [UIFont boldSystemFontOfSize:15.0f];
    _discordHeaderLbl.textColor = [UIColor colorWithRed:0.72f green:0.65f blue:1.0f alpha:1.0f];
    _discordHeaderLbl.text = @"Discord Voice";
    [rightBox addSubview:_discordHeaderLbl];
    [_discordHeaderLbl release];

    _discordScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(12, 46, colW - 24, colH - 58)];
    _discordScroll.backgroundColor = panelBg;
    _discordScroll.opaque = YES;
    _discordScroll.delaysContentTouches = NO;
    _discordScroll.canCancelContentTouches = YES;
    [rightBox addSubview:_discordScroll];
    [_discordScroll release];
}

- (void)rebuildMixerAppsUI {
    if (_isDraggingMixerSlider) return;
    for (UIView *v in [_appsScroll subviews]) [v removeFromSuperview];
    CGFloat w = _appsScroll.bounds.size.width;
    CGFloat y = 0;
    CGFloat rowH = 76.0f;
    UIColor *cardBg = [UIColor colorWithRed:0.125f green:0.145f blue:0.192f alpha:1.0f];

    for (NSInteger i = 0; i < (NSInteger)[_mixerApps count]; i++) {
        NSDictionary *app = [_mixerApps objectAtIndex:i];
        NSString *name = [app objectForKey:@"name"] ?: @"App";
        NSString *iconKey = [app objectForKey:@"iconKey"];
        int vol = [[app objectForKey:@"volume"] intValue];
        BOOL muted = [[app objectForKey:@"muted"] boolValue];

        UIView *card = [[UIView alloc] initWithFrame:CGRectMake(0, y, w, rowH)];
        card.backgroundColor = cardBg;
        card.opaque = YES;
        card.layer.cornerRadius = 12.0f;
        card.layer.borderWidth = 1.0f;
        card.layer.borderColor = [UIColor colorWithRed:0.19f green:0.22f blue:0.29f alpha:1.0f].CGColor;

        CGFloat nameX = 12.0f;
        UIImage *appIcon = iconKey ? [_assetImages objectForKey:[@"appicon:" stringByAppendingString:iconKey]] : nil;
        if (appIcon) {
            UIImageView *iv = [[UIImageView alloc] initWithFrame:CGRectMake(10, 7, 24, 24)];
            iv.backgroundColor = cardBg;
            iv.contentMode = UIViewContentModeScaleAspectFit;
            iv.layer.cornerRadius = 5.0f;
            iv.layer.masksToBounds = YES;
            iv.image = appIcon;
            [card addSubview:iv];
            [iv release];
            nameX = 40.0f;
        }

        UILabel *nLbl = [[UILabel alloc] initWithFrame:CGRectMake(nameX, 8, w - 128 - nameX, 22)];
        nLbl.backgroundColor = cardBg;
        nLbl.opaque = YES;
        nLbl.font = [UIFont boldSystemFontOfSize:14.0f];
        nLbl.textColor = [UIColor whiteColor];
        nLbl.text = name;
        [card addSubview:nLbl];
        [nLbl release];

        UILabel *vLbl = [[UILabel alloc] initWithFrame:CGRectMake(w - 126, 8, 52, 22)];
        vLbl.tag = 900;
        vLbl.backgroundColor = cardBg;
        vLbl.opaque = YES;
        vLbl.textAlignment = NSTextAlignmentRight;
        vLbl.font = [UIFont boldSystemFontOfSize:13.0f];
        vLbl.textColor = [UIColor colorWithRed:0.45f green:0.78f blue:1.0f alpha:1.0f];
        vLbl.text = muted ? @"MUTE" : [NSString stringWithFormat:@"%d%%", vol];
        [card addSubview:vLbl];
        [vLbl release];

        UIButton *mBtn = [UIButton buttonWithType:UIButtonTypeCustom];
        mBtn.frame = CGRectMake(w - 66, 6, 56, 26);
        mBtn.tag = i;
        mBtn.layer.cornerRadius = 7.0f;
        mBtn.titleLabel.font = [UIFont boldSystemFontOfSize:11.0f];
        mBtn.backgroundColor = muted
            ? [UIColor colorWithRed:0.85f green:0.21f blue:0.20f alpha:1.0f]
            : [UIColor colorWithRed:0.20f green:0.24f blue:0.32f alpha:1.0f];
        [mBtn setTitle:(muted ? @"OFF" : @"MUTE") forState:UIControlStateNormal];
        [mBtn addTarget:self action:@selector(onAppMuteTap:) forControlEvents:UIControlEventTouchDown];
        [card addSubview:mBtn];

        UISlider *sl = [[UISlider alloc] initWithFrame:CGRectMake(12, 38, w - 24, 28)];
        sl.tag = i;
        sl.minimumValue = 0.0f;
        sl.maximumValue = 150.0f;
        sl.value = (float)vol;
        sl.continuous = YES;
        [sl addTarget:self action:@selector(onMixerSliderDown) forControlEvents:UIControlEventTouchDown];
        [sl addTarget:self action:@selector(onAppSliderChanged:) forControlEvents:UIControlEventValueChanged];
        [sl addTarget:self action:@selector(onMixerSliderUp) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];
        [card addSubview:sl];
        [sl release];

        [_appsScroll addSubview:card];
        [card release];
        y += rowH + 10.0f;
    }
    _appsScroll.contentSize = CGSizeMake(w, MAX(y, _appsScroll.bounds.size.height));
}

- (void)rebuildDiscordVoiceUI {
    if (_isDraggingMixerSlider) return;
    for (UIView *v in [_discordScroll subviews]) [v removeFromSuperview];
    CGFloat w = _discordScroll.bounds.size.width;
    NSString *ch = [_discordVoice objectForKey:@"channel"];
    NSArray *users = [_discordVoice objectForKey:@"users"];

    if ([ch isKindOfClass:[NSString class]] && [ch length] > 0) {
        _discordHeaderLbl.text = [NSString stringWithFormat:@"Discord Voice — %@", ch];
    } else {
        _discordHeaderLbl.text = @"Discord Voice";
    }

    if (![users isKindOfClass:[NSArray class]] || [users count] == 0) {
        UILabel *empty = [[UILabel alloc] initWithFrame:CGRectMake(10, 40, w - 20, 60)];
        empty.backgroundColor = _discordScroll.backgroundColor;
        empty.opaque = YES;
        empty.numberOfLines = 2;
        empty.textAlignment = NSTextAlignmentCenter;
        empty.font = [UIFont systemFontOfSize:14.0f];
        empty.textColor = [UIColor colorWithRed:0.55f green:0.60f blue:0.70f alpha:1.0f];
        empty.text = ([ch length] > 0)
            ? @"You are alone in the voice channel"
            : @"Join a Discord voice channel\nto adjust each user's volume";
        [_discordScroll addSubview:empty];
        [empty release];
        _discordScroll.contentSize = CGSizeMake(w, _discordScroll.bounds.size.height);
        return;
    }

    CGFloat y = 0;
    CGFloat rowH = 76.0f;
    UIColor *cardBg = [UIColor colorWithRed:0.135f green:0.135f blue:0.215f alpha:1.0f];

    for (NSInteger i = 0; i < (NSInteger)[users count]; i++) {
        NSDictionary *u = [users objectAtIndex:i];
        NSString *uid = [u objectForKey:@"id"] ?: @"";
        NSString *name = [u objectForKey:@"name"] ?: @"User";
        int vol = [[u objectForKey:@"volume"] intValue];
        BOOL muted = [[u objectForKey:@"mute"] boolValue] || (vol == 0);

        UIView *card = [[UIView alloc] initWithFrame:CGRectMake(0, y, w, rowH)];
        card.backgroundColor = cardBg;
        card.opaque = YES;
        card.layer.cornerRadius = 12.0f;
        card.layer.borderWidth = 1.0f;
        card.layer.borderColor = [UIColor colorWithRed:0.24f green:0.22f blue:0.38f alpha:1.0f].CGColor;

        // Clickable circular Discord PP (avatar) — tap to mute + set volume to 0 (with red slash!)
        UIButton *ppBtn = [UIButton buttonWithType:UIButtonTypeCustom];
        ppBtn.frame = CGRectMake(10, 15, 46, 46);
        ppBtn.tag = i;
        ppBtn.backgroundColor = [UIColor colorWithRed:0.34f green:0.40f blue:0.95f alpha:1.0f];
        ppBtn.layer.cornerRadius = 23.0f;
        ppBtn.layer.masksToBounds = YES;
        ppBtn.layer.borderWidth = muted ? 2.5f : 1.5f;
        ppBtn.layer.borderColor = muted
            ? [UIColor colorWithRed:0.92f green:0.22f blue:0.22f alpha:1.0f].CGColor
            : [UIColor colorWithRed:0.45f green:0.42f blue:0.75f alpha:1.0f].CGColor;
        UIImage *avatarImg = ([uid length] > 0)
            ? [_assetImages objectForKey:[@"dcavatar:" stringByAppendingString:uid]]
            : nil;
        if (avatarImg) {
            [ppBtn setImage:avatarImg forState:UIControlStateNormal];
            ppBtn.imageView.contentMode = UIViewContentModeScaleAspectFill;
            ppBtn.imageView.alpha = muted ? 0.45f : 1.0f;
        } else {
            NSString *initial = ([name length] > 0) ? [[name substringToIndex:1] uppercaseString] : @"?";
            ppBtn.titleLabel.font = [UIFont boldSystemFontOfSize:18.0f];
            [ppBtn setTitle:initial forState:UIControlStateNormal];
            [ppBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
        }
        if (muted) {
            UIView *slash = [[UIView alloc] initWithFrame:CGRectMake(-4, 21, 54, 4)];
            slash.backgroundColor = [UIColor colorWithRed:0.95f green:0.22f blue:0.22f alpha:1.0f];
            slash.userInteractionEnabled = NO;
            slash.transform = CGAffineTransformMakeRotation(-0.785398f);
            [ppBtn addSubview:slash];
            [slash release];
        }
        [ppBtn addTarget:self action:@selector(onDiscordUserMuteTap:) forControlEvents:UIControlEventTouchDown];
        [card addSubview:ppBtn];

        UILabel *nLbl = [[UILabel alloc] initWithFrame:CGRectMake(66, 8, w - 134, 22)];
        nLbl.backgroundColor = cardBg;
        nLbl.opaque = YES;
        nLbl.font = [UIFont boldSystemFontOfSize:14.0f];
        nLbl.textColor = muted
            ? [UIColor colorWithRed:0.60f green:0.58f blue:0.68f alpha:1.0f]
            : [UIColor whiteColor];
        nLbl.text = name;
        [card addSubview:nLbl];
        [nLbl release];

        UILabel *vLbl = [[UILabel alloc] initWithFrame:CGRectMake(w - 64, 8, 52, 22)];
        vLbl.tag = 900;
        vLbl.backgroundColor = cardBg;
        vLbl.opaque = YES;
        vLbl.textAlignment = NSTextAlignmentRight;
        vLbl.font = [UIFont boldSystemFontOfSize:13.0f];
        vLbl.textColor = muted
            ? [UIColor colorWithRed:0.95f green:0.32f blue:0.32f alpha:1.0f]
            : [UIColor colorWithRed:0.75f green:0.65f blue:1.0f alpha:1.0f];
        vLbl.text = muted ? @"MUTE" : [NSString stringWithFormat:@"%d%%", vol];
        [card addSubview:vLbl];
        [vLbl release];

        UISlider *sl = [[UISlider alloc] initWithFrame:CGRectMake(66, 40, w - 78, 28)];
        sl.tag = i;
        sl.minimumValue = 0.0f;
        sl.maximumValue = 200.0f;
        sl.value = (float)vol;
        sl.continuous = YES;
        [sl addTarget:self action:@selector(onMixerSliderDown) forControlEvents:UIControlEventTouchDown];
        [sl addTarget:self action:@selector(onDiscordUserSliderChanged:) forControlEvents:UIControlEventValueChanged];
        [sl addTarget:self action:@selector(onMixerSliderUp) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];
        [card addSubview:sl];
        [sl release];

        [_discordScroll addSubview:card];
        [card release];
        y += rowH + 10.0f;
    }
    _discordScroll.contentSize = CGSizeMake(w, MAX(y, _discordScroll.bounds.size.height));
}

- (void)onSoundboardMuteTap {
    const char *tag = "__soundboard__";
    size_t slen = strlen(tag);
    uint8_t buf[32];
    buf[0] = 0;
    buf[1] = 1;
    memcpy(buf + 2, tag, slen);
    [self sendFrameType:MSG_DISCORD_VOL payload:buf length:(uint32_t)(2 + slen)];
}

- (void)onMixerSliderDown { _isDraggingMixerSlider = YES; }
- (void)onMixerSliderUp { _isDraggingMixerSlider = NO; }

- (void)onAppSliderChanged:(UISlider *)slider {
    if (slider.tag >= (NSInteger)[_mixerApps count]) return;
    NSDictionary *app = [_mixerApps objectAtIndex:slider.tag];
    uint32_t appId = (uint32_t)[[app objectForKey:@"id"] unsignedLongValue];
    uint8_t v = (uint8_t)(slider.value + 0.5f);
    UILabel *vLbl = (UILabel *)[slider.superview viewWithTag:900];
    if (vLbl) vLbl.text = [NSString stringWithFormat:@"%d%%", v];
    uint8_t payload[6];
    uint32_t nid = htonl(appId);
    memcpy(payload, &nid, 4);
    payload[4] = v;
    payload[5] = 0;
    [self sendFrameType:MSG_APP_VOL payload:payload length:6];
}

- (void)onAppMuteTap:(UIButton *)sender {
    if (sender.tag >= (NSInteger)[_mixerApps count]) return;
    NSDictionary *app = [_mixerApps objectAtIndex:sender.tag];
    uint32_t appId = (uint32_t)[[app objectForKey:@"id"] unsignedLongValue];
    uint8_t payload[6];
    uint32_t nid = htonl(appId);
    memcpy(payload, &nid, 4);
    payload[4] = 0;
    payload[5] = 1;
    [self sendFrameType:MSG_APP_VOL payload:payload length:6];
}

- (void)onDiscordUserSliderChanged:(UISlider *)slider {
    NSArray *users = [_discordVoice objectForKey:@"users"];
    if (![users isKindOfClass:[NSArray class]] || slider.tag >= (NSInteger)[users count]) return;
    NSDictionary *u = [users objectAtIndex:slider.tag];
    NSString *uid = [u objectForKey:@"id"];
    if (![uid isKindOfClass:[NSString class]]) return;
    uint8_t v = (uint8_t)(slider.value + 0.5f);
    UILabel *vLbl = (UILabel *)[slider.superview viewWithTag:900];
    if (vLbl) vLbl.text = [NSString stringWithFormat:@"%d%%", v];
    NSData *uidData = [uid dataUsingEncoding:NSUTF8StringEncoding];
    NSMutableData *pl = [NSMutableData dataWithCapacity:2 + [uidData length]];
    uint8_t hdr[2] = { v, 0 };
    [pl appendBytes:hdr length:2];
    [pl appendData:uidData];
    [self sendFrameType:MSG_DISCORD_VOL payload:[pl bytes] length:(uint32_t)[pl length]];
}

- (void)onDiscordUserMuteTap:(UIButton *)sender {
    NSArray *users = [_discordVoice objectForKey:@"users"];
    if (![users isKindOfClass:[NSArray class]] || sender.tag >= (NSInteger)[users count]) return;
    NSDictionary *u = [users objectAtIndex:sender.tag];
    NSString *uid = [u objectForKey:@"id"];
    if (![uid isKindOfClass:[NSString class]]) return;
    NSData *uidData = [uid dataUsingEncoding:NSUTF8StringEncoding];
    NSMutableData *pl = [NSMutableData dataWithCapacity:2 + [uidData length]];
    uint8_t hdr[2] = { 0, 1 };
    [pl appendBytes:hdr length:2];
    [pl appendData:uidData];
    [self sendFrameType:MSG_DISCORD_VOL payload:[pl bytes] length:(uint32_t)[pl length]];
}

// ---------------------------------------------------------------------------
// Pre-built Floating Control Dashboard
// - Luminosite Ecrans PC (Tous les ecrans DDC/CI)
// - Luminosite iPad (retroeclairage materiel UIScreen)
// - Input Source (Ecran Principal SKP 27" uniquement)
// - Sortie Son PC (PipeWire dynamic sinks)
// ---------------------------------------------------------------------------
- (void)buildScreenDashboardInWidth:(CGFloat)w height:(CGFloat)h {
    _screenBackdrop = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h - 62.0f)];
    _screenBackdrop.backgroundColor = [UIColor colorWithRed:0.0f green:0.0f blue:0.0f alpha:0.55f];
    _screenBackdrop.hidden = YES;
    _screenBackdrop.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    UITapGestureRecognizer *tapOut = [[UITapGestureRecognizer alloc] initWithTarget:self action:@selector(onCloseScreenDash)];
    [_screenBackdrop addGestureRecognizer:tapOut];
    [tapOut release];
    [self.view insertSubview:_screenBackdrop belowSubview:_dimmerView];
    [_screenBackdrop release];

    CGFloat pw = 420.0f;
    CGFloat ph = h - 40.0f - 72.0f;
    UIColor *panelBg = [UIColor colorWithRed:0.095f green:0.110f blue:0.145f alpha:1.0f];
    _screenPanel = [[UIView alloc] initWithFrame:CGRectMake(w - pw - 14.0f, 40.0f, pw, ph)];
    _screenPanel.autoresizingMask = UIViewAutoresizingFlexibleLeftMargin | UIViewAutoresizingFlexibleHeight;
    _screenPanel.backgroundColor = panelBg;
    _screenPanel.opaque = YES;
    _screenPanel.hidden = YES;
    _screenPanel.layer.cornerRadius = 20.0f;
    _screenPanel.layer.borderWidth = 1.5f;
    _screenPanel.layer.borderColor = [UIColor colorWithRed:0.22f green:0.26f blue:0.35f alpha:1.0f].CGColor;
    [self.view insertSubview:_screenPanel belowSubview:_dimmerView];
    [_screenPanel release];

    UILabel *titleLbl = [[UILabel alloc] initWithFrame:CGRectMake(20, 12, 300, 26)];
    titleLbl.backgroundColor = panelBg;
    titleLbl.opaque = YES;
    titleLbl.font = [UIFont boldSystemFontOfSize:16.0f];
    titleLbl.textColor = [UIColor whiteColor];
    titleLbl.text = @"Control Center";
    [_screenPanel addSubview:titleLbl];
    [titleLbl release];

    _smartHomeBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _smartHomeBtn.frame = CGRectMake(pw - 166, 10, 114, 32);
    _smartHomeBtn.backgroundColor = [UIColor colorWithRed:0.14f green:0.38f blue:0.78f alpha:1.0f];
    _smartHomeBtn.layer.cornerRadius = 16.0f;
    _smartHomeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [_smartHomeBtn setTitle:@"Smart Home" forState:UIControlStateNormal];
    [_smartHomeBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [_smartHomeBtn addTarget:self action:@selector(onOpenSmartHome) forControlEvents:UIControlEventTouchDown];
    [_screenPanel addSubview:_smartHomeBtn];

    UIButton *closeBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    closeBtn.frame = CGRectMake(pw - 44, 10, 32, 32);
    closeBtn.backgroundColor = [UIColor colorWithRed:0.16f green:0.19f blue:0.25f alpha:1.0f];
    closeBtn.layer.cornerRadius = 16.0f;
    closeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.0f];
    [closeBtn setTitle:@"X" forState:UIControlStateNormal];
    [closeBtn addTarget:self action:@selector(onCloseScreenDash) forControlEvents:UIControlEventTouchDown];
    [_screenPanel addSubview:closeBtn];

    // 1. PC Monitors Brightness (ALL screens)
    UILabel *bTitle = [[UILabel alloc] initWithFrame:CGRectMake(20, 48, 280, 20)];
    bTitle.backgroundColor = panelBg;
    bTitle.opaque = YES;
    bTitle.font = [UIFont boldSystemFontOfSize:13.0f];
    bTitle.textColor = [UIColor colorWithRed:0.68f green:0.73f blue:0.82f alpha:1.0f];
    bTitle.text = @"PC Monitors Brightness (All)";
    [_screenPanel addSubview:bTitle];
    [bTitle release];

    _brightValLabel = [[UILabel alloc] initWithFrame:CGRectMake(pw - 90, 48, 70, 20)];
    _brightValLabel.backgroundColor = panelBg;
    _brightValLabel.opaque = YES;
    _brightValLabel.textAlignment = NSTextAlignmentRight;
    _brightValLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    _brightValLabel.textColor = [UIColor colorWithRed:0.95f green:0.75f blue:0.25f alpha:1.0f];
    _brightValLabel.text = @"100%";
    [_screenPanel addSubview:_brightValLabel];
    [_brightValLabel release];

    _brightSlider = [[UISlider alloc] initWithFrame:CGRectMake(20, 72, pw - 40, 28)];
    _brightSlider.minimumValue = 0.0f;
    _brightSlider.maximumValue = 100.0f;
    _brightSlider.value = 100.0f;
    _brightSlider.continuous = YES;
    [_brightSlider addTarget:self action:@selector(onBrightSliderChanged:) forControlEvents:UIControlEventValueChanged];
    [_screenPanel addSubview:_brightSlider];
    [_brightSlider release];

    int presets[5] = { 10, 35, 60, 80, 100 };
    CGFloat preW = floorf((pw - 40.0f - 32.0f) / 5.0f);
    for (int i = 0; i < 5; i++) {
        UIButton *pb = [UIButton buttonWithType:UIButtonTypeCustom];
        pb.frame = CGRectMake(20 + i * (preW + 8), 106, preW, 30);
        pb.tag = presets[i];
        pb.backgroundColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.24f alpha:1.0f];
        pb.layer.cornerRadius = 8.0f;
        pb.titleLabel.font = [UIFont boldSystemFontOfSize:12.0f];
        [pb setTitle:[NSString stringWithFormat:@"%d%%", presets[i]] forState:UIControlStateNormal];
        [pb addTarget:self action:@selector(onBrightPresetTap:) forControlEvents:UIControlEventTouchDown];
        [_screenPanel addSubview:pb];
    }

    // 2. iPad Hardware Brightness
    UILabel *ipTitle = [[UILabel alloc] initWithFrame:CGRectMake(20, 150, 220, 20)];
    ipTitle.backgroundColor = panelBg;
    ipTitle.opaque = YES;
    ipTitle.font = [UIFont boldSystemFontOfSize:13.0f];
    ipTitle.textColor = [UIColor colorWithRed:0.68f green:0.73f blue:0.82f alpha:1.0f];
    ipTitle.text = @"iPad Brightness";
    [_screenPanel addSubview:ipTitle];
    [ipTitle release];

    float initIpadB = [[UIScreen mainScreen] brightness];
    if (initIpadB < 0.05f) initIpadB = 0.8f;
    _ipadBrightValLabel = [[UILabel alloc] initWithFrame:CGRectMake(pw - 90, 150, 70, 20)];
    _ipadBrightValLabel.backgroundColor = panelBg;
    _ipadBrightValLabel.opaque = YES;
    _ipadBrightValLabel.textAlignment = NSTextAlignmentRight;
    _ipadBrightValLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    _ipadBrightValLabel.textColor = [UIColor colorWithRed:0.35f green:0.72f blue:1.0f alpha:1.0f];
    _ipadBrightValLabel.text = [NSString stringWithFormat:@"%d%%", (int)(initIpadB * 100.0f + 0.5f)];
    [_screenPanel addSubview:_ipadBrightValLabel];
    [_ipadBrightValLabel release];

    _ipadBrightSlider = [[UISlider alloc] initWithFrame:CGRectMake(20, 174, pw - 40, 28)];
    _ipadBrightSlider.minimumValue = 0.05f;
    _ipadBrightSlider.maximumValue = 1.0f;
    _ipadBrightSlider.value = initIpadB;
    _ipadBrightSlider.continuous = YES;
    [_ipadBrightSlider addTarget:self action:@selector(onIpadBrightChanged:) forControlEvents:UIControlEventValueChanged];
    [_screenPanel addSubview:_ipadBrightSlider];
    [_ipadBrightSlider release];

    // 3. Input Source — Main Monitor ONLY (SKP 27", bus 6)
    UILabel *inTitle = [[UILabel alloc] initWithFrame:CGRectMake(20, 214, 320, 20)];
    inTitle.backgroundColor = panelBg;
    inTitle.opaque = YES;
    inTitle.font = [UIFont boldSystemFontOfSize:13.0f];
    inTitle.textColor = [UIColor colorWithRed:0.68f green:0.73f blue:0.82f alpha:1.0f];
    inTitle.text = @"Input Source — Main Monitor";
    [_screenPanel addSubview:inTitle];
    [inTitle release];

    NSArray *inNames = [NSArray arrayWithObjects:@"DisplayPort 1", @"DisplayPort 2", @"HDMI 1", nil];
    int inCodes[3] = { 0x0f, 0x10, 0x11 };
    CGFloat bw = floorf((pw - 40.0f - 20.0f) / 3.0f);
    for (int i = 0; i < 3; i++) {
        UIButton *ib = [UIButton buttonWithType:UIButtonTypeCustom];
        ib.frame = CGRectMake(20 + i * (bw + 10.0f), 240, bw, 42.0f);
        ib.tag = inCodes[i];
        ib.backgroundColor = [UIColor colorWithRed:0.16f green:0.20f blue:0.28f alpha:1.0f];
        ib.layer.cornerRadius = 10.0f;
        ib.layer.borderWidth = 1.0f;
        ib.layer.borderColor = [UIColor colorWithRed:0.28f green:0.35f blue:0.48f alpha:1.0f].CGColor;
        ib.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        [ib setTitle:[inNames objectAtIndex:i] forState:UIControlStateNormal];
        [ib addTarget:self action:@selector(onInputSourceTap:) forControlEvents:UIControlEventTouchDown];
        [_screenPanel addSubview:ib];
    }

    // 4. PC Audio Output Selector (PipeWire Sinks)
    UILabel *auTitle = [[UILabel alloc] initWithFrame:CGRectMake(20, 296, 260, 20)];
    auTitle.backgroundColor = panelBg;
    auTitle.opaque = YES;
    auTitle.font = [UIFont boldSystemFontOfSize:13.0f];
    auTitle.textColor = [UIColor colorWithRed:0.68f green:0.73f blue:0.82f alpha:1.0f];
    auTitle.text = @"PC Audio Output";
    [_screenPanel addSubview:auTitle];
    [auTitle release];

    _sinksContainer = [[UIScrollView alloc] initWithFrame:CGRectMake(20, 322, pw - 40, ph - 338)];
    _sinksContainer.alwaysBounceVertical = YES;
    _sinksContainer.showsVerticalScrollIndicator = YES;
    _sinksContainer.backgroundColor = panelBg;
    _sinksContainer.opaque = YES;
    _sinksContainer.delaysContentTouches = NO;
    _sinksContainer.canCancelContentTouches = YES;
    [_screenPanel addSubview:_sinksContainer];
    [_sinksContainer release];
}

- (void)rebuildAudioSinksUI {
    for (UIView *v in [_sinksContainer subviews]) [v removeFromSuperview];
    if (![_audioSinks isKindOfClass:[NSArray class]] || [_audioSinks count] == 0) return;

    NSInteger count = (NSInteger)[_audioSinks count];
    _sinksContainer.contentSize = CGSizeMake(_sinksContainer.bounds.size.width, count * (44.0f + 10.0f));
    CGFloat cw = _sinksContainer.bounds.size.width;
    CGFloat gap = 10.0f;
    CGFloat bh = 44.0f;

    for (NSInteger i = 0; i < count; i++) {
        NSDictionary *sk = [_audioSinks objectAtIndex:i];
        NSString *lbl = [sk objectForKey:@"label"] ?: [sk objectForKey:@"name"] ?: @"Audio";
        BOOL active = [[sk objectForKey:@"active"] boolValue];

        UIButton *sb = [UIButton buttonWithType:UIButtonTypeCustom];
        sb.frame = CGRectMake(0, i * (bh + gap), cw, bh);
        sb.tag = i;
        sb.layer.cornerRadius = 10.0f;
        sb.layer.borderWidth = 1.0f;
        sb.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        sb.titleLabel.lineBreakMode = NSLineBreakByTruncatingTail;
        sb.contentEdgeInsets = UIEdgeInsetsMake(0, 12, 0, 12);
        [sb setTitle:lbl forState:UIControlStateNormal];
        if (active) {
            sb.backgroundColor = [UIColor colorWithRed:0.14f green:0.53f blue:0.25f alpha:1.0f];
            sb.layer.borderColor = [UIColor colorWithRed:0.25f green:0.82f blue:0.45f alpha:1.0f].CGColor;
        } else {
            sb.backgroundColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.24f alpha:1.0f];
            sb.layer.borderColor = [UIColor colorWithRed:0.24f green:0.29f blue:0.38f alpha:1.0f].CGColor;
        }
        [sb addTarget:self action:@selector(onAudioSinkTap:) forControlEvents:UIControlEventTouchUpInside];
        [_sinksContainer addSubview:sb];
    }
}

- (void)onToggleScreenDash:(UIButton *)sender {
    BOOL show = _screenPanel.hidden;
    if (show) {
        float b = [[UIScreen mainScreen] brightness];
        if (b >= 0.05f) {
            _ipadBrightSlider.value = b;
            _ipadBrightValLabel.text = [NSString stringWithFormat:@"%d%%", (int)(b * 100.0f + 0.5f)];
        }
    }
    _screenBackdrop.hidden = !show;
    _screenPanel.hidden = !show;
    _screenBtn.backgroundColor = show
        ? [UIColor colorWithRed:0.18f green:0.44f blue:0.93f alpha:1.0f]
        : [UIColor colorWithRed:0.114f green:0.129f blue:0.165f alpha:1.0f];
}

- (void)onCloseScreenDash {
    _screenBackdrop.hidden = YES;
    _screenPanel.hidden = YES;
    if (_smartHomeOverlay) _smartHomeOverlay.hidden = YES;
    _screenBtn.backgroundColor = [UIColor colorWithRed:0.114f green:0.129f blue:0.165f alpha:1.0f];
}

- (void)buildSmartHomeOverlayIfNeeded {
    if (_smartHomeOverlay) return;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;
    UIColor *panelBg = [UIColor colorWithRed:0.068f green:0.080f blue:0.112f alpha:1.0f];
    CGFloat pw = 680.0f, ph = 480.0f;

    _smartHomeOverlay = [[UIView alloc] initWithFrame:CGRectMake(floorf((w - pw) / 2.0f), h - ph - 18.0f, pw, ph)];
    _smartHomeOverlay.backgroundColor = panelBg;
    _smartHomeOverlay.opaque = YES;
    _smartHomeOverlay.hidden = YES;
    _smartHomeOverlay.layer.cornerRadius = 18.0f;
    _smartHomeOverlay.layer.borderWidth = 1.5f;
    _smartHomeOverlay.layer.borderColor = [UIColor colorWithRed:0.22f green:0.27f blue:0.38f alpha:1.0f].CGColor;
    [self.view insertSubview:_smartHomeOverlay belowSubview:_dimmerView];
    [_smartHomeOverlay release];

    UILabel *hdr = [[UILabel alloc] initWithFrame:CGRectMake(20, 14, 340, 26)];
    hdr.backgroundColor = panelBg;
    hdr.opaque = YES;
    hdr.font = [UIFont boldSystemFontOfSize:17.0f];
    hdr.textColor = [UIColor whiteColor];
    hdr.text = @"Smart Home — Govee & Meross";
    [_smartHomeOverlay addSubview:hdr];
    [hdr release];

    UIButton *cBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    cBtn.frame = CGRectMake(pw - 86, 12, 70, 30);
    cBtn.backgroundColor = [UIColor colorWithRed:0.16f green:0.19f blue:0.26f alpha:1.0f];
    cBtn.layer.cornerRadius = 8.0f;
    cBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [cBtn setTitle:@"Close" forState:UIControlStateNormal];
    [cBtn addTarget:self action:@selector(onCloseSmartHome) forControlEvents:UIControlEventTouchDown];
    [_smartHomeOverlay addSubview:cBtn];

    UIButton *allOnBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    allOnBtn.frame = CGRectMake(20, 52, 314, 42);
    allOnBtn.backgroundColor = [UIColor colorWithRed:0.12f green:0.56f blue:0.30f alpha:1.0f];
    allOnBtn.layer.cornerRadius = 10.0f;
    allOnBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.5f];
    [allOnBtn setTitle:@"Turn All On" forState:UIControlStateNormal];
    allOnBtn.tag = 1;
    [allOnBtn addTarget:self action:@selector(onSmartHomeAuto:) forControlEvents:UIControlEventTouchDown];
    [_smartHomeOverlay addSubview:allOnBtn];

    UIButton *allOffBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    allOffBtn.frame = CGRectMake(346, 52, 314, 42);
    allOffBtn.backgroundColor = [UIColor colorWithRed:0.68f green:0.18f blue:0.22f alpha:1.0f];
    allOffBtn.layer.cornerRadius = 10.0f;
    allOffBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.5f];
    [allOffBtn setTitle:@"Turn All Off" forState:UIControlStateNormal];
    allOffBtn.tag = 2;
    [allOffBtn addTarget:self action:@selector(onSmartHomeAuto:) forControlEvents:UIControlEventTouchDown];
    [_smartHomeOverlay addSubview:allOffBtn];

    _smartHomeList = [[UIScrollView alloc] initWithFrame:CGRectMake(14, 106, pw - 28, ph - 120)];
    _smartHomeList.backgroundColor = panelBg;
    _smartHomeList.opaque = YES;
    _smartHomeList.delaysContentTouches = NO;
    _smartHomeList.canCancelContentTouches = YES;
    [_smartHomeOverlay addSubview:_smartHomeList];
    [_smartHomeList release];
}

- (void)sendSmartHomeDict:(NSDictionary *)dict {
    if (!dict) return;
    NSData *jd = [NSJSONSerialization dataWithJSONObject:dict options:0 error:nil];
    if (jd && [jd length] > 0) {
        [self sendFrameType:MSG_SMARTHOME_CMD payload:[jd bytes] length:(uint32_t)[jd length]];
    }
}

- (void)onSmartHomeAuto:(UIButton *)sender {
    NSString *trig = (sender.tag == 1) ? @"on_boot" : @"on_shutdown";
    [self sendSmartHomeDict:[NSDictionary dictionaryWithObject:trig forKey:@"run"]];
}

- (void)onSmartHomeBrightDrag:(UISlider *)slider {
    int pct = (int)(slider.value + 0.5f);
    if (pct < 1) pct = 1;
    if (pct > 100) pct = 100;
    UILabel *lbl = [_smartHomeBrightLabels objectForKey:[NSNumber numberWithInteger:slider.tag]];
    if (lbl) lbl.text = [NSString stringWithFormat:@"%d%%", pct];
}

- (void)onSmartHomeBrightRelease:(UISlider *)slider {
    int pct = (int)(slider.value + 0.5f);
    if (pct < 1) pct = 1;
    if (pct > 100) pct = 100;
    UILabel *lbl = [_smartHomeBrightLabels objectForKey:[NSNumber numberWithInteger:slider.tag]];
    if (lbl) lbl.text = [NSString stringWithFormat:@"%d%%", pct];
    NSInteger idx = slider.tag;
    if (_smartHomeBrightDevIds && idx >= 0 && idx < (NSInteger)[_smartHomeBrightDevIds count]) {
        NSString *did = [_smartHomeBrightDevIds objectAtIndex:idx];
        [self sendSmartHomeDict:[NSDictionary dictionaryWithObjectsAndKeys:
            did, @"device_id",
            @"brightness", @"action",
            [NSNumber numberWithInt:pct], @"value", nil]];
    }
}

- (void)onSmartHomeWheelPicked:(ColorWheelView *)wheel {
    if (!wheel || !wheel.deviceId || !wheel.selectedHex) return;
    [self sendSmartHomeDict:[NSDictionary dictionaryWithObjectsAndKeys:
        wheel.deviceId, @"device_id",
        @"color", @"action",
        wheel.selectedHex, @"value", nil]];
}

- (void)onSmartHomeBtn:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (_smartHomeCmds && idx >= 0 && idx < (NSInteger)[_smartHomeCmds count]) {
        [self sendSmartHomeDict:[_smartHomeCmds objectAtIndex:idx]];
    }
}

- (void)rebuildSmartHomeUI {
    if (!_smartHomeList) return;
    for (UIView *v in [_smartHomeList subviews]) [v removeFromSuperview];
    if (!_smartHomeCmds) _smartHomeCmds = [[NSMutableArray alloc] init];
    [_smartHomeCmds removeAllObjects];
    if (!_smartHomeBrightDevIds) _smartHomeBrightDevIds = [[NSMutableArray alloc] init];
    [_smartHomeBrightDevIds removeAllObjects];
    if (!_smartHomeBrightLabels) _smartHomeBrightLabels = [[NSMutableDictionary alloc] init];
    [_smartHomeBrightLabels removeAllObjects];

    CGFloat lw = _smartHomeList.bounds.size.width;
    NSArray *devs = [_smartHome objectForKey:@"devices"];
    if (![devs isKindOfClass:[NSArray class]] || [devs count] == 0) {
        UILabel *empty = [[UILabel alloc] initWithFrame:CGRectMake(16, 100, lw - 32, 60)];
        empty.backgroundColor = _smartHomeList.backgroundColor;
        empty.opaque = YES;
        empty.numberOfLines = 2;
        empty.textAlignment = NSTextAlignmentCenter;
        empty.font = [UIFont systemFontOfSize:14.5f];
        empty.textColor = [UIColor colorWithRed:0.55f green:0.62f blue:0.74f alpha:1.0f];
        empty.text = @"No smart devices synced yet.\nOpen http://127.0.0.1:8765/smarthome on your PC to sync Meross & Govee.";
        [_smartHomeList addSubview:empty];
        [empty release];
        _smartHomeList.contentSize = CGSizeMake(lw, _smartHomeList.bounds.size.height);
        return;
    }

    CGFloat y = 0.0f;
    UIColor *rowBg = [UIColor colorWithRed:0.105f green:0.125f blue:0.175f alpha:1.0f];
    for (NSInteger i = 0; i < (NSInteger)[devs count]; i++) {
        NSDictionary *d = [devs objectAtIndex:i];
        NSString *did = [d objectForKey:@"id"] ?: @"";
        NSString *name = [d objectForKey:@"name"] ?: @"Device";
        NSString *brand = [d objectForKey:@"brand"] ?: @"";
        BOOL isGovee = [brand isEqualToString:@"govee"];
        BOOL hasColor = isGovee || [[d objectForKey:@"has_color"] boolValue];
        BOOL hasBright = isGovee || [[d objectForKey:@"has_brightness"] boolValue];
        CGFloat rowH = hasColor ? 186.0f : (hasBright ? 98.0f : 58.0f);

        UIView *row = [[UIView alloc] initWithFrame:CGRectMake(0, y, lw, rowH - 8.0f)];
        row.backgroundColor = rowBg;
        row.opaque = YES;

        UILabel *nl = [[UILabel alloc] initWithFrame:CGRectMake(14, 10, 320, 26)];
        nl.backgroundColor = rowBg;
        nl.opaque = YES;
        nl.font = [UIFont boldSystemFontOfSize:15.0f];
        nl.textColor = [UIColor whiteColor];
        nl.text = [NSString stringWithFormat:@"%@  (%@)", name, [brand uppercaseString]];
        [row addSubview:nl];
        [nl release];

        NSInteger onTag = (NSInteger)[_smartHomeCmds count];
        [_smartHomeCmds addObject:[NSDictionary dictionaryWithObjectsAndKeys:did, @"device_id", @"on", @"action", nil]];
        UIButton *onB = [UIButton buttonWithType:UIButtonTypeCustom];
        onB.frame = CGRectMake(lw - 146, 9, 62, 32);
        onB.backgroundColor = [UIColor colorWithRed:0.12f green:0.58f blue:0.30f alpha:1.0f];
        onB.layer.cornerRadius = 8.0f;
        onB.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        [onB setTitle:@"ON" forState:UIControlStateNormal];
        onB.tag = onTag;
        [onB addTarget:self action:@selector(onSmartHomeBtn:) forControlEvents:UIControlEventTouchDown];
        [row addSubview:onB];

        NSInteger offTag = (NSInteger)[_smartHomeCmds count];
        [_smartHomeCmds addObject:[NSDictionary dictionaryWithObjectsAndKeys:did, @"device_id", @"off", @"action", nil]];
        UIButton *offB = [UIButton buttonWithType:UIButtonTypeCustom];
        offB.frame = CGRectMake(lw - 74, 9, 62, 32);
        offB.backgroundColor = [UIColor colorWithRed:0.68f green:0.18f blue:0.20f alpha:1.0f];
        offB.layer.cornerRadius = 8.0f;
        offB.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        [offB setTitle:@"OFF" forState:UIControlStateNormal];
        offB.tag = offTag;
        [offB addTarget:self action:@selector(onSmartHomeBtn:) forControlEvents:UIControlEventTouchDown];
        [row addSubview:offB];

        if (hasColor) {
            ColorWheelView *wheel = [[ColorWheelView alloc] initWithFrame:CGRectMake(14, 44, 128, 128)];
            wheel.deviceId = did;
            wheel.parentScroll = _smartHomeList;
            wheel.target = self;
            wheel.action = @selector(onSmartHomeWheelPicked:);

            UIView *sw = [[UIView alloc] initWithFrame:CGRectMake(158, 48, 28, 28)];
            sw.backgroundColor = [UIColor colorWithRed:0.31f green:0.76f blue:0.97f alpha:1.0f];
            sw.layer.cornerRadius = 14.0f;
            sw.layer.borderWidth = 1.5f;
            sw.layer.borderColor = [UIColor whiteColor].CGColor;
            [row addSubview:sw];
            wheel.swatchView = sw;
            [sw release];

            UILabel *hl = [[UILabel alloc] initWithFrame:CGRectMake(194, 51, 96, 22)];
            hl.backgroundColor = rowBg;
            hl.opaque = YES;
            hl.font = [UIFont boldSystemFontOfSize:13.5f];
            hl.textColor = [UIColor colorWithRed:0.78f green:0.84f blue:0.94f alpha:1.0f];
            hl.text = @"#4FC3F7";
            [row addSubview:hl];
            wheel.hexLabel = hl;
            [hl release];

            [row addSubview:wheel];
            [wheel release];

            // Snapshots / Ambilight buttons to the right of the color wheel
            CGFloat sx = 158.0f;
            NSArray *snaps = [d objectForKey:@"snapshots"];
            if ([snaps isKindOfClass:[NSArray class]]) {
                for (NSInteger si = 0; si < (NSInteger)[snaps count] && si < 3 && sx + 115.0f < lw; si++) {
                    NSDictionary *sn = [snaps objectAtIndex:si];
                    id sval = [sn objectForKey:@"value"];
                    NSString *sname = [sn objectForKey:@"name"] ?: @"Snapshot";
                    if (sval) {
                        NSInteger sTag = (NSInteger)[_smartHomeCmds count];
                        [_smartHomeCmds addObject:[NSDictionary dictionaryWithObjectsAndKeys:did, @"device_id", @"snapshot", @"action", sval, @"value", nil]];
                        UIButton *sBtn = [UIButton buttonWithType:UIButtonTypeCustom];
                        sBtn.frame = CGRectMake(sx, 86, 132, 32);
                        sBtn.backgroundColor = [UIColor colorWithRed:0.42f green:0.24f blue:0.66f alpha:1.0f];
                        sBtn.layer.cornerRadius = 8.0f;
                        sBtn.titleLabel.font = [UIFont boldSystemFontOfSize:12.5f];
                        [sBtn setTitle:sname forState:UIControlStateNormal];
                        sBtn.tag = sTag;
                        [sBtn addTarget:self action:@selector(onSmartHomeBtn:) forControlEvents:UIControlEventTouchDown];
                        [row addSubview:sBtn];
                        sx += 140.0f;
                    }
                }
            }
        }

        if (hasBright) {
            CGFloat bx = hasColor ? 158.0f : 14.0f;
            CGFloat sy = hasColor ? 132.0f : 50.0f;
            UILabel *bl = [[UILabel alloc] initWithFrame:CGRectMake(bx, sy + 4, 76, 22)];
            bl.backgroundColor = rowBg;
            bl.opaque = YES;
            bl.font = [UIFont boldSystemFontOfSize:12.5f];
            bl.textColor = [UIColor colorWithRed:0.68f green:0.74f blue:0.84f alpha:1.0f];
            bl.text = @"Brightness";
            [row addSubview:bl];
            [bl release];

            NSInteger bIdx = (NSInteger)[_smartHomeBrightDevIds count];
            [_smartHomeBrightDevIds addObject:did];

            UISlider *sl = [[UISlider alloc] initWithFrame:CGRectMake(bx + 80, sy, lw - (bx + 80) - 62, 30)];
            sl.minimumValue = 1.0f;
            sl.maximumValue = 100.0f;
            sl.value = 100.0f;
            sl.continuous = YES;
            sl.tag = bIdx;
            if ([sl respondsToSelector:@selector(setMinimumTrackTintColor:)]) {
                sl.minimumTrackTintColor = [UIColor colorWithRed:0.31f green:0.76f blue:0.97f alpha:1.0f];
            }
            [sl addTarget:self action:@selector(onSmartHomeBrightDrag:) forControlEvents:UIControlEventValueChanged];
            [sl addTarget:self action:@selector(onSmartHomeBrightRelease:) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside];
            [row addSubview:sl];
            [sl release];

            UILabel *vl = [[UILabel alloc] initWithFrame:CGRectMake(lw - 56, sy + 4, 44, 22)];
            vl.backgroundColor = rowBg;
            vl.opaque = YES;
            vl.textAlignment = NSTextAlignmentRight;
            vl.font = [UIFont boldSystemFontOfSize:13.0f];
            vl.textColor = [UIColor colorWithRed:0.95f green:0.78f blue:0.28f alpha:1.0f];
            vl.text = @"100%";
            [_smartHomeBrightLabels setObject:vl forKey:[NSNumber numberWithInteger:bIdx]];
            [row addSubview:vl];
            [vl release];
        }

        [_smartHomeList addSubview:row];
        [row release];
        y += rowH;
    }
    _smartHomeList.contentSize = CGSizeMake(lw, MAX(y, _smartHomeList.bounds.size.height));
}

- (void)onOpenSmartHome {
    [self onCloseScreenDash];
    [self buildSmartHomeOverlayIfNeeded];
    [self rebuildSmartHomeUI];
    _screenBackdrop.hidden = NO;
    _smartHomeOverlay.hidden = NO;
}

- (void)onCloseSmartHome {
    _screenBackdrop.hidden = YES;
    if (_smartHomeOverlay) _smartHomeOverlay.hidden = YES;
}

- (void)sendAllMonitorsBrightness:(int)val {
    if (val < 0) val = 0;
    if (val > 100) val = 100;
    _pcBrightness = val;
    _brightValLabel.text = [NSString stringWithFormat:@"%d%%", val];
    // bus 0 = ALL PC monitors simultaneously!
    uint8_t payload[3] = { 0, 0x10, (uint8_t)val };
    [self sendFrameType:MSG_MONITOR payload:payload length:3];
}

- (void)onBrightSliderChanged:(UISlider *)slider {
    int val = (int)(slider.value + 0.5f);
    if (val != _pcBrightness) {
        [self sendAllMonitorsBrightness:val];
    }
}

- (void)onBrightPresetTap:(UIButton *)sender {
    int val = (int)sender.tag;
    _brightSlider.value = (float)val;
    [self sendAllMonitorsBrightness:val];
}

- (void)onIpadBrightChanged:(UISlider *)slider {
    float v = slider.value;
    [[UIScreen mainScreen] setBrightness:v];
    _ipadBrightValLabel.text = [NSString stringWithFormat:@"%d%%", (int)(v * 100.0f + 0.5f)];
}

- (void)onInputSourceTap:(UIButton *)sender {
    sender.backgroundColor = [UIColor colorWithRed:0.18f green:0.44f blue:0.93f alpha:1.0f];
    // Main monitor SKP 27" = bus 6
    uint8_t payload[3] = { 6, 0x60, (uint8_t)sender.tag };
    [self sendFrameType:MSG_MONITOR payload:payload length:3];
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.25 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        sender.backgroundColor = [UIColor colorWithRed:0.16f green:0.20f blue:0.28f alpha:1.0f];
    });
}

- (void)onAudioSinkTap:(UIButton *)sender {
    if (![_audioSinks isKindOfClass:[NSArray class]] || sender.tag >= (NSInteger)[_audioSinks count]) return;
    NSDictionary *sk = [_audioSinks objectAtIndex:sender.tag];
    NSString *name = [sk objectForKey:@"name"];
    if (![name isKindOfClass:[NSString class]] || [name length] == 0) return;
    NSData *utf8 = [name dataUsingEncoding:NSUTF8StringEncoding];
    [self sendFrameType:MSG_AUDIO_SINK payload:[utf8 bytes] length:(uint32_t)[utf8 length]];
}

// ---------------------------------------------------------------------------
// Outgoing USB Frame Sender (lock-protected, <1ms)
// ---------------------------------------------------------------------------
- (void)sendFrameType:(uint8_t)type payload:(const void *)data length:(uint32_t)len {
    pthread_mutex_lock(&_sockMutex);
    int fd = _clientSock;
    if (fd >= 0) {
        uint8_t hdr[5];
        hdr[0] = type;
        uint32_t nlen = htonl(len);
        memcpy(hdr + 1, &nlen, 4);
        ssize_t r1 = send(fd, hdr, 5, 0);
        if (r1 == 5 && len > 0 && data != NULL) {
            send(fd, data, len, 0);
        }
    }
    pthread_mutex_unlock(&_sockMutex);
}

// ---------------------------------------------------------------------------
// Bottom Flat Pill Slider (zero view rebuild on switch!)
// ---------------------------------------------------------------------------
static BOOL readExactIOKitBattery(int *outPct, BOOL *outCharging) {
    typedef CFTypeRef (*CopyInfoFn)(void);
    typedef CFArrayRef (*CopyListFn)(CFTypeRef);
    typedef CFDictionaryRef (*GetDescFn)(CFTypeRef, CFTypeRef);

    static void *iokit = NULL;
    static CopyInfoFn fnCopyInfo = NULL;
    static CopyListFn fnCopyList = NULL;
    static GetDescFn fnGetDesc = NULL;
    if (!iokit) {
        iokit = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY);
        if (iokit) {
            fnCopyInfo = (CopyInfoFn)dlsym(iokit, "IOPSCopyPowerSourcesInfo");
            fnCopyList = (CopyListFn)dlsym(iokit, "IOPSCopyPowerSourcesList");
            fnGetDesc = (GetDescFn)dlsym(iokit, "IOPSGetPowerSourceDescription");
        }
    }
    if (!fnCopyInfo || !fnCopyList || !fnGetDesc) return NO;

    CFTypeRef blob = fnCopyInfo();
    if (!blob) return NO;
    CFArrayRef list = fnCopyList(blob);
    BOOL ok = NO;
    if (list && CFArrayGetCount(list) > 0) {
        CFDictionaryRef desc = fnGetDesc(blob, CFArrayGetValueAtIndex(list, 0));
        if (desc) {
            NSDictionary *d = (NSDictionary *)desc;
            NSNumber *cur = [d objectForKey:@"Current Capacity"];
            NSNumber *max = [d objectForKey:@"Max Capacity"];
            if (cur && max && [max intValue] > 0) {
                int p = (int)roundf(([cur floatValue] * 100.0f) / [max floatValue]);
                if (p < 0) p = 0;
                if (p > 100) p = 100;
                *outPct = p;
                NSNumber *chg = [d objectForKey:@"Is Charging"];
                NSString *state = [d objectForKey:@"Power Source State"];
                *outCharging = ([chg boolValue] || [state isEqualToString:@"AC Power"]);
                ok = YES;
            }
        }
    }
    if (list) CFRelease(list);
    CFRelease(blob);
    return ok;
}

- (void)updateBatteryUI {
    int pct = -1;
    BOOL charging = NO;
    if (!readExactIOKitBattery(&pct, &charging)) {
        UIDevice *dev = [UIDevice currentDevice];
        float lvl = [dev batteryLevel];
        UIDeviceBatteryState st = [dev batteryState];
        if (lvl < 0.0f) {
            _battLabel.text = @"USB";
            _battLabel.textColor = [UIColor colorWithRed:0.78f green:0.82f blue:0.88f alpha:1.0f];
            _battFill.frame = CGRectMake(2.5f, 2.5f, 23.0f, 10.0f);
            _battFill.backgroundColor = [UIColor colorWithRed:0.25f green:0.82f blue:0.45f alpha:1.0f];
            return;
        }
        pct = (int)(lvl * 100.0f + 0.5f);
        if (pct < 0) pct = 0;
        if (pct > 100) pct = 100;
        charging = (st == UIDeviceBatteryStateCharging || st == UIDeviceBatteryStateFull);
    }

    _battLabel.text = [NSString stringWithFormat:@"%d%%", pct];
    _battLabel.textColor = charging
        ? [UIColor colorWithRed:0.35f green:0.88f blue:0.52f alpha:1.0f]
        : [UIColor colorWithRed:0.78f green:0.82f blue:0.88f alpha:1.0f];

    CGFloat fillW = MAX(2.0f, floorf(23.0f * ((float)pct / 100.0f)));
    _battFill.frame = CGRectMake(2.5f, 2.5f, fillW, 10.0f);
    if (charging) {
        _battFill.backgroundColor = [UIColor colorWithRed:0.25f green:0.82f blue:0.45f alpha:1.0f];
    } else if (pct <= 20) {
        _battFill.backgroundColor = [UIColor colorWithRed:0.90f green:0.26f blue:0.25f alpha:1.0f];
    } else if (pct <= 40) {
        _battFill.backgroundColor = [UIColor colorWithRed:0.95f green:0.65f blue:0.25f alpha:1.0f];
    } else {
        _battFill.backgroundColor = [UIColor colorWithRed:0.25f green:0.82f blue:0.45f alpha:1.0f];
    }
}

- (void)updateStatusText {
    NSString *tr = (_transportName && [_transportName length] > 0) ? _transportName : @"USB";
    if (!_usbConnected) {
        _statusLabel.text = @"Waiting for PC...";
        _statusDot.backgroundColor = [UIColor colorWithRed:0.95f green:0.65f blue:0.25f alpha:1.0f];
    } else if (_odConnected) {
        _statusLabel.text = [NSString stringWithFormat:@"%@ + OpenDeck", tr];
        _statusDot.backgroundColor = [UIColor colorWithRed:0.25f green:0.82f blue:0.45f alpha:1.0f];
    } else {
        _statusLabel.text = [NSString stringWithFormat:@"%@ Connected", tr];
        _statusDot.backgroundColor = [UIColor colorWithRed:0.35f green:0.68f blue:1.0f alpha:1.0f];
    }
}

- (void)applyBrightness {
    NSInteger b = _brightness;
    if (b < 15) b = 15;
    if (b > 100) b = 100;
    if (b >= 99) {
        _dimmerView.hidden = YES;
    } else {
        _dimmerView.hidden = NO;
        _dimmerView.alpha = (100.0f - (float)b) / 100.0f;
    }
}

- (void)rebuildPillButtons {
    for (UIButton *b in _pillButtons) [b removeFromSuperview];
    [_pillButtons removeAllObjects];

    NSArray *titles = [NSArray arrayWithObjects:@"OpenDeck", @"Monitoring", @"Mixer", nil];
    NSInteger count = 3;
    CGFloat w = self.view.bounds.size.width;
    CGFloat segW = 130.0f;
    CGFloat trackW = MIN(w - 280.0f, segW * count + 6.0f);
    CGFloat itemW = (trackW - 6.0f) / (CGFloat)count;
    _pillTrack.frame = CGRectMake(w - trackW - 142.0f, 8, trackW, 42.0f);

    for (NSInteger s = 0; s < count; s++) {
        UIButton *btn = [UIButton buttonWithType:UIButtonTypeCustom];
        btn.frame = CGRectMake(3.0f + s * itemW, 3.0f, itemW, 36.0f);
        btn.tag = s;
        btn.backgroundColor = [UIColor clearColor];
        btn.titleLabel.font = [UIFont boldSystemFontOfSize:14.0f];
        [btn setTitle:[titles objectAtIndex:s] forState:UIControlStateNormal];
        [btn addTarget:self action:@selector(onTabTap:) forControlEvents:UIControlEventTouchDown];
        [_pillTrack addSubview:btn];
        [_pillButtons addObject:btn];
    }
    [self updatePillSelectionAnimated:NO];
}

- (void)updatePillSelectionAnimated:(BOOL)animated {
    NSInteger count = (NSInteger)[_pillButtons count];
    if (count == 0) return;
    CGFloat itemW = (_pillTrack.bounds.size.width - 6.0f) / (CGFloat)count;
    UIColor *inactiveCol = [UIColor colorWithRed:0.62f green:0.67f blue:0.76f alpha:1.0f];

    for (NSInteger s = 0; s < count; s++) {
        UIButton *btn = [_pillButtons objectAtIndex:s];
        BOOL active = (_activeTab == s);
        [btn setTitleColor:(active ? [UIColor whiteColor] : inactiveCol) forState:UIControlStateNormal];
    }

    CGRect targetThumb = CGRectMake(3.0f + _activeTab * itemW, 3.0f, itemW, 36.0f);
    UIColor *thumbColor = [UIColor colorWithRed:0.43f green:0.25f blue:0.79f alpha:1.0f];
    if (_activeTab == 1) thumbColor = [UIColor colorWithRed:0.18f green:0.44f blue:0.93f alpha:1.0f];
    else if (_activeTab == 2) thumbColor = [UIColor colorWithRed:0.14f green:0.58f blue:0.35f alpha:1.0f];

    // Instant 0ms view switch (all 3 views are pre-built!)
    _openDeckView.hidden = (_activeTab != 0);
    _monitoringView.hidden = (_activeTab != 1);
    _mixerView.hidden = (_activeTab != 2);
    uint8_t tabByte = (uint8_t)_activeTab;
    [self sendFrameType:MSG_ACTIVE_TAB payload:&tabByte length:1];

    if (animated) {
        [UIView animateWithDuration:0.07 delay:0 options:UIViewAnimationOptionCurveEaseOut animations:^{
            _pillThumb.frame = targetThumb;
            _pillThumb.backgroundColor = thumbColor;
        } completion:nil];
    } else {
        _pillThumb.frame = targetThumb;
        _pillThumb.backgroundColor = thumbColor;
    }
}

- (void)onPillSwipe:(UISwipeGestureRecognizer *)gr {
    if (gr.direction == UISwipeGestureRecognizerDirectionRight && _activeTab < 2) {
        _activeTab++;
        [self updatePillSelectionAnimated:YES];
    } else if (gr.direction == UISwipeGestureRecognizerDirectionLeft && _activeTab > 0) {
        _activeTab--;
        [self updatePillSelectionAnimated:YES];
    }
}

- (void)onTabTap:(UIButton *)sender {
    if (_activeTab == sender.tag) return;
    _activeTab = sender.tag;
    [self updatePillSelectionAnimated:YES];
}

// ---------------------------------------------------------------------------
// Pre-built OpenDeck Grid (built once, zero masksToBounds offscreen overhead!)
// ---------------------------------------------------------------------------
- (void)rebuildOpenDeckView {
    for (UIView *v in [_openDeckView subviews]) [v removeFromSuperview];
    [_odButtons removeAllObjects];

    CGRect area = _openDeckView.bounds;
    NSInteger rows = MAX(1, _odRows);
    NSInteger cols = MAX(1, _odCols);
    CGFloat gap = 16.0f;
    CGFloat pad = 18.0f;
    CGFloat availW = area.size.width - pad * 2.0f;
    CGFloat availH = area.size.height - pad * 2.0f;

    CGFloat keyW = floorf((availW - gap * (cols - 1)) / cols);
    CGFloat keyH = floorf((availH - gap * (rows - 1)) / rows);
    CGFloat keySize = MIN(MIN(keyW, keyH), 180.0f);
    _odKeySize = keySize;
    if (!_odPrewarmStarted && _odDiskCacheDir) {
        _odPrewarmStarted = YES;
        CGFloat warmSize = keySize;
        dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_LOW, 0), ^{
            NSAutoreleasePool *wp = [[NSAutoreleasePool alloc] init];
            NSArray *files = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:_odDiskCacheDir error:nil];
            NSInteger loaded = 0;
            for (NSString *fn in files) {
                if (loaded >= 96) break;
                if ([fn length] != 20 || ![fn hasSuffix:@".jpg"]) continue;
                unsigned long long hv = 0;
                if (sscanf([fn UTF8String], "%16llx.jpg", &hv) != 1) continue;
                NSNumber *hKey = [NSNumber numberWithUnsignedLongLong:(uint64_t)hv];
                BOOL already = NO;
                @synchronized(_odImgCache) {
                    already = ([_odImgCache objectForKey:hKey] != nil);
                }
                if (already) continue;
                NSData *d = [NSData dataWithContentsOfFile:[_odDiskCacheDir stringByAppendingPathComponent:fn]];
                if (!d) continue;
                UIImage *raw = [UIImage imageWithData:d];
                if (!raw) continue;
                UIImage *rounded = makeRoundedKeyImage(raw, warmSize, 16.0f);
                if (rounded) {
                    @synchronized(_odImgCache) {
                        if (![_odImgCache objectForKey:hKey]) {
                            [_odImgCache setObject:rounded forKey:hKey];
                            [_odImgCacheOrder addObject:hKey];
                            if ([_odImgCacheOrder count] > OD_IMG_CACHE_MAX) {
                                NSNumber *evict = [_odImgCacheOrder objectAtIndex:0];
                                [_odImgCache removeObjectForKey:evict];
                                [_odImgCacheOrder removeObjectAtIndex:0];
                            }
                        }
                    }
                    loaded++;
                }
            }
            [wp release];
        });
    }

    CGFloat totalW = cols * keySize + (cols - 1) * gap;
    CGFloat totalH = rows * keySize + (rows - 1) * gap;
    CGFloat startX = floorf((area.size.width - totalW) / 2.0f);
    CGFloat startY = floorf((area.size.height - totalH) / 2.0f);

    NSInteger pos = 0;
    for (NSInteger r = 0; r < rows; r++) {
        for (NSInteger c = 0; c < cols; c++) {
            CGRect f = CGRectMake(startX + c * (keySize + gap),
                                  startY + r * (keySize + gap),
                                  keySize, keySize);
            UIButton *btn = [UIButton buttonWithType:UIButtonTypeCustom];
            btn.frame = f;
            btn.tag = pos;
            btn.layer.cornerRadius = 18.0f;
            btn.layer.borderWidth = 2.0f;
            // masksToBounds = NO avoids 15 offscreen GPU passes per frame on PowerVR SGX535!
            btn.layer.masksToBounds = NO;
            btn.adjustsImageWhenHighlighted = NO;

            UIImage *img = [_odImages objectForKey:[NSNumber numberWithInteger:pos]];
            if (img) {
                [btn setImage:img forState:UIControlStateNormal];
                btn.backgroundColor = [UIColor colorWithRed:0.043f green:0.051f blue:0.071f alpha:1.0f];
                btn.layer.borderColor = [UIColor colorWithRed:0.15f green:0.17f blue:0.22f alpha:1.0f].CGColor;
            } else {
                btn.backgroundColor = [UIColor colorWithRed:0.067f green:0.078f blue:0.110f alpha:1.0f];
                btn.layer.borderColor = [UIColor colorWithRed:0.12f green:0.14f blue:0.19f alpha:1.0f].CGColor;
            }

            [btn addTarget:self action:@selector(onODKeyDown:) forControlEvents:UIControlEventTouchDown];
            [btn addTarget:self action:@selector(onODKeyUp:) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];

            [_openDeckView addSubview:btn];
            [_odButtons setObject:btn forKey:[NSNumber numberWithInteger:pos]];
            pos++;
        }
    }
}

- (void)onODKeyDown:(UIButton *)sender {
    sender.layer.borderColor = [UIColor colorWithRed:0.35f green:0.65f blue:1.0f alpha:1.0f].CGColor;
    sender.layer.borderWidth = 3.0f;
    uint8_t pos = (uint8_t)sender.tag;
    [self sendFrameType:MSG_OD_KEY_DOWN payload:&pos length:1];
}

- (void)onODKeyUp:(UIButton *)sender {
    BOOL hasImg = ([sender imageForState:UIControlStateNormal] != nil);
    sender.layer.borderWidth = 2.0f;
    sender.layer.borderColor = hasImg
        ? [UIColor colorWithRed:0.15f green:0.17f blue:0.22f alpha:1.0f].CGColor
        : [UIColor colorWithRed:0.12f green:0.14f blue:0.19f alpha:1.0f].CGColor;
    uint8_t pos = (uint8_t)sender.tag;
    [self sendFrameType:MSG_OD_KEY_UP payload:&pos length:1];
}

// ---------------------------------------------------------------------------
// Pre-built Monitoring / Custom Page Grid (built once, opaque labels!)
// ---------------------------------------------------------------------------
- (void)rebuildMonitoringView {
    for (UIView *v in [_monitoringView subviews]) [v removeFromSuperview];
    [_widgetLabels removeAllObjects];
    [_widgetSubLabels removeAllObjects];
    [_widgetGraphs removeAllObjects];

    NSArray *pages = [_config objectForKey:@"pages"];
    if (![pages isKindOfClass:[NSArray class]] || [pages count] == 0) return;
    if (_currentPage >= (NSInteger)[pages count]) _currentPage = 0;

    CGRect area = _monitoringView.bounds;
    NSDictionary *page = [pages objectAtIndex:_currentPage];
    NSInteger cols = [[page objectForKey:@"cols"] integerValue];
    NSInteger rows = [[page objectForKey:@"rows"] integerValue];
    if (cols <= 0) cols = 4;
    if (rows <= 0) rows = 2;

    NSArray *buttons = [page objectForKey:@"buttons"];
    CGFloat gap = 14.0f;
    CGFloat pad = 16.0f;
    CGFloat cellW = floorf((area.size.width - pad * 2.0f - gap * (cols - 1)) / cols);
    CGFloat cellH = floorf((area.size.height - pad * 2.0f - gap * (rows - 1)) / rows);

    NSInteger idx = 0;
    for (NSInteger r = 0; r < rows; r++) {
        for (NSInteger c = 0; c < cols; c++) {
            CGRect f = CGRectMake(pad + c * (cellW + gap),
                                  pad + r * (cellH + gap),
                                  cellW, cellH);
            id rawBtn = (idx < (NSInteger)[buttons count]) ? [buttons objectAtIndex:idx] : nil;
            NSDictionary *b = [rawBtn isKindOfClass:[NSDictionary class]] ? rawBtn : nil;

            if (!b) {
                UIView *empty = [[UIView alloc] initWithFrame:f];
                empty.backgroundColor = [UIColor colorWithRed:0.08f green:0.09f blue:0.12f alpha:1.0f];
                empty.layer.cornerRadius = 16.0f;
                empty.layer.borderWidth = 1.0f;
                empty.layer.borderColor = [UIColor colorWithRed:0.13f green:0.15f blue:0.20f alpha:1.0f].CGColor;
                [_monitoringView addSubview:empty];
                [empty release];
                idx++;
                continue;
            }

            NSString *stateKey = [NSString stringWithFormat:@"%d:%d", (int)_currentPage, (int)idx];
            BOOL isToggled = [[_toggleStates objectForKey:stateKey] boolValue];
            NSDictionary *stateOn = [[b objectForKey:@"toggle"] boolValue] && isToggled ? [b objectForKey:@"stateOn"] : nil;
            NSDictionary *active = [stateOn isKindOfClass:[NSDictionary class]] ? stateOn : b;

            UIButton *tile = [UIButton buttonWithType:UIButtonTypeCustom];
            tile.frame = f;
            tile.tag = idx;
            tile.layer.cornerRadius = 16.0f;
            tile.layer.borderWidth = 2.0f;

            UIColor *bg = colorFromHex([active objectForKey:@"color"] ?: [b objectForKey:@"color"],
                                       [UIColor colorWithRed:0.086f green:0.106f blue:0.133f alpha:1.0f]);
            UIColor *bd = colorFromHex([active objectForKey:@"borderColor"] ?: [b objectForKey:@"borderColor"] ?: [active objectForKey:@"color"] ?: [b objectForKey:@"color"],
                                       [UIColor colorWithRed:0.20f green:0.23f blue:0.29f alpha:1.0f]);
            UIColor *fg = colorFromHex([active objectForKey:@"textColor"] ?: [b objectForKey:@"textColor"],
                                       [UIColor whiteColor]);
            tile.backgroundColor = bg;
            tile.layer.borderColor = bd.CGColor;

            NSString *widgetKey = [b objectForKey:@"widget"];
            NSString *subWidgetKey = [b objectForKey:@"subWidget"];
            NSString *graphWidgetKey = [b objectForKey:@"graphWidget"];
            BOOL isVol = ([widgetKey isKindOfClass:[NSString class]] && [widgetKey isEqualToString:@"volume"]);
            BOOL hasGraph = ([widgetKey isKindOfClass:[NSString class]] && !isVol && ![widgetKey isEqualToString:@"clock"]);

            NSString *iconTxt = [active objectForKey:@"icon"] ?: [b objectForKey:@"icon"] ?: @"";
            if ([widgetKey isKindOfClass:[NSString class]] && [widgetKey length] > 0) {
                NSString *wVal = [_widgets objectForKey:widgetKey];
                iconTxt = wVal ? wVal : @"--";
            }
            NSString *labelTxt = [active objectForKey:@"label"] ?: [b objectForKey:@"label"] ?: @"";
            NSString *subTxt = [b objectForKey:@"subtitle"] ?: @"";
            if ([subWidgetKey isKindOfClass:[NSString class]] && [subWidgetKey length] > 0) {
                NSString *sw = [_widgets objectForKey:subWidgetKey];
                if (sw) subTxt = sw;
            }

            // Clean 3-tier header (Title -> Big Value -> Large Multi-line Info) + bottom Sparkline!
            UILabel *nameLbl = [[UILabel alloc] initWithFrame:CGRectMake(14, 10, cellW - 28, 22)];
            nameLbl.backgroundColor = bg;
            nameLbl.opaque = YES;
            nameLbl.textAlignment = NSTextAlignmentLeft;
            nameLbl.font = [UIFont boldSystemFontOfSize:16.0f];
            nameLbl.textColor = [UIColor colorWithRed:0.68f green:0.73f blue:0.82f alpha:1.0f];
            nameLbl.text = [labelTxt uppercaseString];
            nameLbl.userInteractionEnabled = NO;
            [tile addSubview:nameLbl];
            [nameLbl release];

            UILabel *iconLbl = [[UILabel alloc] initWithFrame:CGRectMake(14, 34, cellW - 28, 46)];
            iconLbl.backgroundColor = bg;
            iconLbl.opaque = YES;
            iconLbl.textAlignment = NSTextAlignmentLeft;
            iconLbl.font = [UIFont boldSystemFontOfSize:40.0f];
            iconLbl.adjustsFontSizeToFitWidth = YES;
            iconLbl.minimumFontSize = 22.0f;
            iconLbl.textColor = fg;
            iconLbl.text = iconTxt;
            iconLbl.userInteractionEnabled = NO;
            [tile addSubview:iconLbl];
            if ([widgetKey isKindOfClass:[NSString class]] && [widgetKey length] > 0) {
                [_widgetLabels setObject:iconLbl forKey:[NSNumber numberWithInteger:idx]];
            }
            [iconLbl release];

            UILabel *subLbl = [[UILabel alloc] initWithFrame:CGRectMake(14, 82, cellW - 28, 82)];
            subLbl.backgroundColor = bg;
            subLbl.opaque = YES;
            subLbl.textAlignment = NSTextAlignmentLeft;
            subLbl.numberOfLines = 3;
            subLbl.font = [UIFont boldSystemFontOfSize:21.0f];
            subLbl.textColor = bd;
            subLbl.text = subTxt;
            subLbl.userInteractionEnabled = NO;
            [tile addSubview:subLbl];
            if ([subWidgetKey isKindOfClass:[NSString class]] && [subWidgetKey length] > 0) {
                [_widgetSubLabels setObject:subLbl forKey:[NSNumber numberWithInteger:idx]];
            }
            [subLbl release];

            if (hasGraph) {
                CGFloat gy = 168.0f;
                CGFloat gh = MAX(60.0f, cellH - gy - 10.0f);
                SparklineView *sv = [[SparklineView alloc] initWithFrame:CGRectMake(10, gy, cellW - 20, gh)
                                                                   color:bd
                                                                 bgColor:bg];
                NSString *gSrc = ([graphWidgetKey isKindOfClass:[NSString class]] && [_widgets objectForKey:graphWidgetKey])
                    ? [_widgets objectForKey:graphWidgetKey]
                    : iconTxt;
                float initP = parseWidgetPercent(gSrc);
                if (initP >= 0.0f) [sv pushValue:initP];
                [tile addSubview:sv];
                [_widgetGraphs setObject:sv forKey:[NSNumber numberWithInteger:idx]];
                [sv release];
            }

            [tile addTarget:self action:@selector(onCustomBtnTap:) forControlEvents:UIControlEventTouchDown];

            if (isVol) {
                CGFloat btnW = floorf((cellW - 24.0f) / 2.0f);
                CGFloat btnH = 44.0f;
                CGFloat btnY = cellH - btnH - 10.0f;
                UIColor *vBg = [UIColor colorWithRed:0.16f green:0.20f blue:0.26f alpha:1.0f];

                UIButton *vMinus = [UIButton buttonWithType:UIButtonTypeCustom];
                vMinus.frame = CGRectMake(10, btnY, btnW, btnH);
                vMinus.tag = -2;
                vMinus.backgroundColor = vBg;
                vMinus.layer.cornerRadius = 10.0f;
                vMinus.layer.borderWidth = 1.0f;
                vMinus.layer.borderColor = [UIColor colorWithRed:0.30f green:0.35f blue:0.44f alpha:1.0f].CGColor;
                vMinus.titleLabel.font = [UIFont boldSystemFontOfSize:26.0f];
                [vMinus setTitle:@"-" forState:UIControlStateNormal];
                [vMinus addTarget:self action:@selector(onVolumeBtnDown:) forControlEvents:UIControlEventTouchDown];
                [vMinus addTarget:self action:@selector(onVolumeBtnUp:) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];
                [tile addSubview:vMinus];

                UIButton *vPlus = [UIButton buttonWithType:UIButtonTypeCustom];
                vPlus.frame = CGRectMake(cellW - btnW - 10, btnY, btnW, btnH);
                vPlus.tag = 2;
                vPlus.backgroundColor = vBg;
                vPlus.layer.cornerRadius = 10.0f;
                vPlus.layer.borderWidth = 1.0f;
                vPlus.layer.borderColor = [UIColor colorWithRed:0.30f green:0.35f blue:0.44f alpha:1.0f].CGColor;
                vPlus.titleLabel.font = [UIFont boldSystemFontOfSize:26.0f];
                [vPlus setTitle:@"+" forState:UIControlStateNormal];
                [vPlus addTarget:self action:@selector(onVolumeBtnDown:) forControlEvents:UIControlEventTouchDown];
                [vPlus addTarget:self action:@selector(onVolumeBtnUp:) forControlEvents:UIControlEventTouchUpInside | UIControlEventTouchUpOutside | UIControlEventTouchCancel];
                [tile addSubview:vPlus];
            }

            [_monitoringView addSubview:tile];
            idx++;
        }
    }
}

- (void)buildMonDetailOverlayIfNeeded {
    if (_monDetailOverlay) return;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;
    UIColor *bg = [UIColor colorWithRed:0.043f green:0.051f blue:0.075f alpha:1.0f];
    UIColor *cardBg = [UIColor colorWithRed:0.078f green:0.094f blue:0.133f alpha:1.0f];

    _monDetailOverlay = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h)];
    _monDetailOverlay.backgroundColor = bg;
    _monDetailOverlay.opaque = YES;
    _monDetailOverlay.hidden = YES;
    _monDetailOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view insertSubview:_monDetailOverlay belowSubview:_dimmerView];
    [_monDetailOverlay release];

    // Top bar
    UIView *hdr = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, 58)];
    hdr.backgroundColor = [UIColor colorWithRed:0.060f green:0.072f blue:0.102f alpha:1.0f];
    hdr.opaque = YES;
    [_monDetailOverlay addSubview:hdr];
    [hdr release];

    _monDetailAccentDot = [[UIView alloc] initWithFrame:CGRectMake(20, 21, 14, 14)];
    _monDetailAccentDot.backgroundColor = [UIColor colorWithRed:0.25f green:0.72f blue:0.35f alpha:1.0f];
    _monDetailAccentDot.layer.cornerRadius = 7.0f;
    [hdr addSubview:_monDetailAccentDot];
    [_monDetailAccentDot release];

    _monDetailTitleLbl = [[UILabel alloc] initWithFrame:CGRectMake(44, 13, 460, 32)];
    _monDetailTitleLbl.backgroundColor = hdr.backgroundColor;
    _monDetailTitleLbl.opaque = YES;
    _monDetailTitleLbl.font = [UIFont boldSystemFontOfSize:22.0f];
    _monDetailTitleLbl.textColor = [UIColor whiteColor];
    _monDetailTitleLbl.text = @"CPU";
    [hdr addSubview:_monDetailTitleLbl];
    [_monDetailTitleLbl release];

    UIButton *closeBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    closeBtn.frame = CGRectMake(w - 118, 12, 98, 34);
    closeBtn.backgroundColor = [UIColor colorWithRed:0.16f green:0.20f blue:0.28f alpha:1.0f];
    closeBtn.layer.cornerRadius = 10.0f;
    closeBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.0f];
    [closeBtn setTitle:@"Close" forState:UIControlStateNormal];
    [closeBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [closeBtn addTarget:self action:@selector(onCloseMonDetail) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:closeBtn];

    // Left pane: Live Value + Stats + Big Curve
    CGFloat paneY = 72.0f;
    CGFloat paneH = h - paneY - 18.0f;
    CGFloat leftW = floorf((w - 50.0f) * 0.48f);
    CGFloat rightX = 18.0f + leftW + 14.0f;
    CGFloat rightW = w - rightX - 18.0f;

    UIView *leftCard = [[UIView alloc] initWithFrame:CGRectMake(18, paneY, leftW, paneH)];
    leftCard.backgroundColor = cardBg;
    leftCard.opaque = YES;
    leftCard.layer.cornerRadius = 16.0f;
    leftCard.layer.borderWidth = 1.0f;
    leftCard.layer.borderColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.26f alpha:1.0f].CGColor;
    [_monDetailOverlay addSubview:leftCard];
    [leftCard release];

    _monDetailValLbl = [[UILabel alloc] initWithFrame:CGRectMake(20, 18, leftW - 40, 56)];
    _monDetailValLbl.backgroundColor = cardBg;
    _monDetailValLbl.opaque = YES;
    _monDetailValLbl.font = [UIFont boldSystemFontOfSize:48.0f];
    _monDetailValLbl.textColor = [UIColor whiteColor];
    _monDetailValLbl.text = @"--";
    [leftCard addSubview:_monDetailValLbl];
    [_monDetailValLbl release];

    _monDetailSubLbl = [[UILabel alloc] initWithFrame:CGRectMake(20, 78, leftW - 40, 92)];
    _monDetailSubLbl.backgroundColor = cardBg;
    _monDetailSubLbl.opaque = YES;
    _monDetailSubLbl.numberOfLines = 4;
    _monDetailSubLbl.font = [UIFont systemFontOfSize:17.0f];
    _monDetailSubLbl.textColor = [UIColor colorWithRed:0.65f green:0.72f blue:0.84f alpha:1.0f];
    _monDetailSubLbl.text = @"";
    [leftCard addSubview:_monDetailSubLbl];
    [_monDetailSubLbl release];

    CGFloat gY = 184.0f;
    CGFloat gH = paneH - gY - 22.0f;
    _monDetailGraph = [[SparklineView alloc] initWithFrame:CGRectMake(16, gY, leftW - 32, gH)
                                                     color:[UIColor colorWithRed:0.25f green:0.72f blue:0.35f alpha:1.0f]
                                                   bgColor:[UIColor colorWithRed:0.055f green:0.068f blue:0.098f alpha:1.0f]];
    [leftCard addSubview:_monDetailGraph];
    [_monDetailGraph release];

    // Right pane: Top Apps sorted by usage + Quit button
    UIView *rightCard = [[UIView alloc] initWithFrame:CGRectMake(rightX, paneY, rightW, paneH)];
    rightCard.backgroundColor = cardBg;
    rightCard.opaque = YES;
    rightCard.layer.cornerRadius = 16.0f;
    rightCard.layer.borderWidth = 1.0f;
    rightCard.layer.borderColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.26f alpha:1.0f].CGColor;
    [_monDetailOverlay addSubview:rightCard];
    [rightCard release];

    _monDetailListHdr = [[UILabel alloc] initWithFrame:CGRectMake(18, 14, rightW - 36, 26)];
    _monDetailListHdr.backgroundColor = cardBg;
    _monDetailListHdr.opaque = YES;
    _monDetailListHdr.font = [UIFont boldSystemFontOfSize:16.0f];
    _monDetailListHdr.textColor = [UIColor colorWithRed:0.78f green:0.84f blue:0.94f alpha:1.0f];
    _monDetailListHdr.text = @"Top Apps";
    [rightCard addSubview:_monDetailListHdr];
    [_monDetailListHdr release];

    _monDetailProcScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(12, 48, rightW - 24, paneH - 60)];
    _monDetailProcScroll.delaysContentTouches = NO;
    _monDetailProcScroll.canCancelContentTouches = YES;
    _monDetailProcScroll.backgroundColor = cardBg;
    _monDetailProcScroll.opaque = YES;
    [rightCard addSubview:_monDetailProcScroll];
    [_monDetailProcScroll release];
}

- (void)rebuildMonDetailProcsUI {
    if (!_monDetailProcScroll) return;
    for (UIView *v in [_monDetailProcScroll subviews]) [v removeFromSuperview];
    CGFloat sw = _monDetailProcScroll.bounds.size.width;
    if (![_monDetailProcs isKindOfClass:[NSArray class]] || [_monDetailProcs count] == 0) {
        UILabel *empty = [[UILabel alloc] initWithFrame:CGRectMake(16, 120, sw - 32, 44)];
        empty.backgroundColor = _monDetailProcScroll.backgroundColor;
        empty.opaque = YES;
        empty.textAlignment = NSTextAlignmentCenter;
        empty.font = [UIFont systemFontOfSize:15.0f];
        empty.textColor = [UIColor colorWithRed:0.52f green:0.58f blue:0.68f alpha:1.0f];
        empty.text = @"Loading active apps...";
        [_monDetailProcScroll addSubview:empty];
        [empty release];
        _monDetailProcScroll.contentSize = CGSizeMake(sw, _monDetailProcScroll.bounds.size.height);
        return;
    }

    // 100% opaque flat rows (no cornerRadius/clipsToBounds on scrolling rows -> locked 60 FPS!)
    UIColor *rowA = [UIColor colorWithRed:0.098f green:0.118f blue:0.165f alpha:1.0f];
    UIColor *rowB = [UIColor colorWithRed:0.082f green:0.098f blue:0.138f alpha:1.0f];
    UIColor *accent = _monDetailAccent ?: [UIColor colorWithRed:0.31f green:0.76f blue:0.97f alpha:1.0f];
    CGFloat rowH = 54.0f;
    NSInteger n = (NSInteger)[_monDetailProcs count];

    for (NSInteger i = 0; i < n; i++) {
        NSDictionary *p = [_monDetailProcs objectAtIndex:i];
        int pid = [[p objectForKey:@"pid"] intValue];
        NSString *name = [p objectForKey:@"name"] ?: @"App";
        NSString *val = [p objectForKey:@"val"] ?: @"";
        NSString *sub = [p objectForKey:@"sub"] ?: @"";
        UIColor *rbg = (i % 2 == 0) ? rowA : rowB;

        UIView *row = [[UIView alloc] initWithFrame:CGRectMake(0, i * rowH, sw, rowH - 2.0f)];
        row.backgroundColor = rbg;
        row.opaque = YES;

        UILabel *rk = [[UILabel alloc] initWithFrame:CGRectMake(10, 14, 30, 24)];
        rk.backgroundColor = rbg;
        rk.opaque = YES;
        rk.font = [UIFont boldSystemFontOfSize:13.0f];
        rk.textColor = [UIColor colorWithRed:0.48f green:0.55f blue:0.66f alpha:1.0f];
        rk.text = [NSString stringWithFormat:@"#%d", (int)(i + 1)];
        [row addSubview:rk];
        [rk release];

        UILabel *nl = [[UILabel alloc] initWithFrame:CGRectMake(42, 7, sw - 238, 22)];
        nl.backgroundColor = rbg;
        nl.opaque = YES;
        nl.font = [UIFont boldSystemFontOfSize:15.0f];
        nl.textColor = [UIColor whiteColor];
        nl.text = name;
        [row addSubview:nl];
        [nl release];

        UILabel *pl = [[UILabel alloc] initWithFrame:CGRectMake(42, 30, sw - 238, 16)];
        pl.backgroundColor = rbg;
        pl.opaque = YES;
        pl.font = [UIFont systemFontOfSize:11.5f];
        pl.textColor = [UIColor colorWithRed:0.50f green:0.56f blue:0.68f alpha:1.0f];
        pl.text = sub;
        [row addSubview:pl];
        [pl release];

        UILabel *vl = [[UILabel alloc] initWithFrame:CGRectMake(sw - 190, 13, 108, 26)];
        vl.backgroundColor = rbg;
        vl.opaque = YES;
        vl.textAlignment = NSTextAlignmentRight;
        vl.font = [UIFont boldSystemFontOfSize:14.0f];
        vl.textColor = accent;
        vl.text = val;
        [row addSubview:vl];
        [vl release];

        UIButton *qBtn = [UIButton buttonWithType:UIButtonTypeCustom];
        qBtn.frame = CGRectMake(sw - 74, 10, 64, 32);
        qBtn.backgroundColor = [UIColor colorWithRed:0.72f green:0.18f blue:0.22f alpha:1.0f];
        qBtn.layer.cornerRadius = 7.0f;
        qBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        [qBtn setTitle:@"Quit" forState:UIControlStateNormal];
        [qBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
        qBtn.tag = pid;
        [qBtn addTarget:self action:@selector(onKillProcBtn:) forControlEvents:UIControlEventTouchDown];
        [row addSubview:qBtn];

        [_monDetailProcScroll addSubview:row];
        [row release];
    }
    _monDetailProcScroll.contentSize = CGSizeMake(sw, MAX(n * rowH, _monDetailProcScroll.bounds.size.height));
}

- (void)onKillProcBtn:(UIButton *)sender {
    uint32_t pid = (uint32_t)sender.tag;
    if (pid <= 1) return;
    sender.backgroundColor = [UIColor colorWithRed:0.35f green:0.38f blue:0.44f alpha:1.0f];
    [sender setTitle:@"..." forState:UIControlStateNormal];
    uint32_t npid = htonl(pid);
    [self sendFrameType:MSG_KILL_PROC payload:&npid length:4];
}

- (void)openMonitoringDetailForIndex:(NSInteger)btnIdx {
    NSArray *pages = [_config objectForKey:@"pages"];
    if (![pages isKindOfClass:[NSArray class]] || _currentPage >= (NSInteger)[pages count]) return;
    NSArray *btns = [[pages objectAtIndex:_currentPage] objectForKey:@"buttons"];
    if (![btns isKindOfClass:[NSArray class]] || btnIdx < 0 || btnIdx >= (NSInteger)[btns count]) return;
    NSDictionary *btnCfg = [btns objectAtIndex:btnIdx];
    if (![btnCfg isKindOfClass:[NSDictionary class]]) return;
    NSString *wk = [btnCfg objectForKey:@"widget"];
    if (![wk isKindOfClass:[NSString class]] || [wk length] == 0) return;

    [self buildMonDetailOverlayIfNeeded];
    _monDetailIdx = btnIdx;
    [_monDetailMetric release];
    _monDetailMetric = [wk retain];
    [_monDetailProcs release];
    _monDetailProcs = nil;

    UIColor *accent = colorFromHex([btnCfg objectForKey:@"borderColor"], [UIColor colorWithRed:0.31f green:0.76f blue:0.97f alpha:1.0f]);
    [_monDetailAccent release];
    _monDetailAccent = [accent retain];
    _monDetailAccentDot.backgroundColor = accent;
    NSString *title = [btnCfg objectForKey:@"label"] ?: wk;
    _monDetailTitleLbl.text = title;
    _monDetailListHdr.text = [NSString stringWithFormat:@"Top Apps — %@", title];

    NSString *val = [_widgets objectForKey:wk] ?: @"--";
    _monDetailValLbl.text = val;
    NSString *swk = [btnCfg objectForKey:@"subWidget"];
    NSString *sub = (swk && [_widgets objectForKey:swk]) ? [_widgets objectForKey:swk] : ([btnCfg objectForKey:@"subtitle"] ?: @"");
    _monDetailSubLbl.text = sub;

    [_monDetailGraph setLineColor:accent];
    SparklineView *tileGraph = [_widgetGraphs objectForKey:[NSNumber numberWithInteger:btnIdx]];
    [_monDetailGraph copyHistoryFrom:tileGraph];
    [self rebuildMonDetailProcsUI];

    _monDetailOverlay.hidden = NO;
    [self.view bringSubviewToFront:_monDetailOverlay];

    NSData *md = [wk dataUsingEncoding:NSUTF8StringEncoding];
    [self sendFrameType:MSG_MON_SELECT payload:[md bytes] length:(uint32_t)[md length]];
}

- (void)onCloseMonDetail {
    if (_monDetailOverlay) _monDetailOverlay.hidden = YES;
    [_monDetailMetric release];
    _monDetailMetric = nil;
    [self sendFrameType:MSG_MON_SELECT payload:NULL length:0];
}

// ---------------------------------------------------------------------------
// Full-Screen Antigravity Local Sessions Viewer (Left: Sessions, Right: Live Log)
// ---------------------------------------------------------------------------
- (void)buildAgyOverlayIfNeeded {
    if (_agyOverlay) return;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;
    UIColor *bg = [UIColor colorWithRed:0.043f green:0.051f blue:0.075f alpha:1.0f];
    UIColor *cardBg = [UIColor colorWithRed:0.078f green:0.094f blue:0.133f alpha:1.0f];

    _agyOverlay = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h)];
    _agyOverlay.backgroundColor = bg;
    _agyOverlay.opaque = YES;
    _agyOverlay.hidden = YES;
    _agyOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view insertSubview:_agyOverlay belowSubview:_dimmerView];
    [_agyOverlay release];

    UIView *hdr = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, 58)];
    hdr.backgroundColor = [UIColor colorWithRed:0.055f green:0.068f blue:0.098f alpha:1.0f];
    hdr.opaque = YES;
    [_agyOverlay addSubview:hdr];
    [hdr release];

    UIView *hdrSep = [[UIView alloc] initWithFrame:CGRectMake(0, 57, w, 1)];
    hdrSep.backgroundColor = [UIColor colorWithRed:0.13f green:0.17f blue:0.25f alpha:1.0f];
    hdrSep.opaque = YES;
    [hdr addSubview:hdrSep];
    [hdrSep release];

    _agyCollapseBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _agyCollapseBtn.frame = CGRectMake(16, 12, 74, 34);
    _agyCollapseBtn.backgroundColor = [UIColor colorWithRed:0.11f green:0.14f blue:0.20f alpha:1.0f];
    _agyCollapseBtn.layer.cornerRadius = 17.0f;
    _agyCollapseBtn.layer.borderWidth = 1.0f;
    _agyCollapseBtn.layer.borderColor = [UIColor colorWithRed:0.20f green:0.25f blue:0.35f alpha:1.0f].CGColor;
    _agyCollapseBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [_agyCollapseBtn setTitle:@"Hide" forState:UIControlStateNormal];
    [_agyCollapseBtn setTitleColor:[UIColor colorWithRed:0.78f green:0.84f blue:0.94f alpha:1.0f] forState:UIControlStateNormal];
    [_agyCollapseBtn addTarget:self action:@selector(onToggleAgySidebar) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:_agyCollapseBtn];

    UILabel *tl = [[UILabel alloc] initWithFrame:CGRectMake(102, 13, 360, 32)];
    tl.backgroundColor = hdr.backgroundColor;
    tl.opaque = YES;
    tl.font = [UIFont boldSystemFontOfSize:20.0f];
    tl.textColor = [UIColor colorWithRed:0.94f green:0.96f blue:1.0f alpha:1.0f];
    tl.text = @"Antigravity";
    [hdr addSubview:tl];
    [tl release];

    UIButton *newBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    newBtn.frame = CGRectMake(w - 318, 12, 86, 34);
    newBtn.backgroundColor = [UIColor colorWithRed:0.11f green:0.44f blue:0.30f alpha:1.0f];
    newBtn.layer.cornerRadius = 17.0f;
    newBtn.layer.borderWidth = 1.0f;
    newBtn.layer.borderColor = [UIColor colorWithRed:0.20f green:0.80f blue:0.56f alpha:0.55f].CGColor;
    newBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.5f];
    [newBtn setTitle:@"New" forState:UIControlStateNormal];
    [newBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [newBtn addTarget:self action:@selector(onNewAgySessionTap) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:newBtn];

    _agyStopBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _agyStopBtn.frame = CGRectMake(w - 416, 12, 88, 34);
    _agyStopBtn.backgroundColor = [UIColor colorWithRed:0.58f green:0.14f blue:0.18f alpha:1.0f];
    _agyStopBtn.layer.cornerRadius = 17.0f;
    _agyStopBtn.layer.borderWidth = 1.0f;
    _agyStopBtn.layer.borderColor = [UIColor colorWithRed:0.92f green:0.34f blue:0.38f alpha:0.55f].CGColor;
    _agyStopBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.5f];
    [_agyStopBtn setTitle:@"Stop" forState:UIControlStateNormal];
    [_agyStopBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    _agyStopBtn.hidden = YES;
    [_agyStopBtn addTarget:self action:@selector(onStopAgySessionTap) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:_agyStopBtn];

    UIButton *refBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    refBtn.frame = CGRectMake(w - 222, 12, 94, 34);
    refBtn.backgroundColor = [UIColor colorWithRed:0.12f green:0.32f blue:0.62f alpha:1.0f];
    refBtn.layer.cornerRadius = 17.0f;
    refBtn.layer.borderWidth = 1.0f;
    refBtn.layer.borderColor = [UIColor colorWithRed:0.24f green:0.58f blue:0.94f alpha:0.55f].CGColor;
    refBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.5f];
    [refBtn setTitle:@"Refresh" forState:UIControlStateNormal];
    [refBtn addTarget:self action:@selector(onRefreshAgySessions) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:refBtn];

    UIButton *cBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    cBtn.frame = CGRectMake(w - 118, 12, 98, 34);
    cBtn.backgroundColor = [UIColor colorWithRed:0.13f green:0.16f blue:0.24f alpha:1.0f];
    cBtn.layer.cornerRadius = 17.0f;
    cBtn.layer.borderWidth = 1.0f;
    cBtn.layer.borderColor = [UIColor colorWithRed:0.24f green:0.29f blue:0.40f alpha:1.0f].CGColor;
    cBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.5f];
    [cBtn setTitle:@"Close" forState:UIControlStateNormal];
    [cBtn addTarget:self action:@selector(onCloseAgyOverlay) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:cBtn];

    CGFloat py = 72.0f;
    CGFloat ph = h - py - 18.0f;
    CGFloat leftW = 344.0f;
    CGFloat rightX = 18.0f + leftW + 12.0f;
    CGFloat rightW = w - rightX - 18.0f;

    _agyLeftCard = [[UIView alloc] initWithFrame:CGRectMake(18, py, leftW, ph)];
    _agyLeftCard.backgroundColor = cardBg;
    _agyLeftCard.opaque = YES;
    _agyLeftCard.layer.cornerRadius = 14.0f;
    _agyLeftCard.layer.borderWidth = 1.0f;
    _agyLeftCard.layer.borderColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.26f alpha:1.0f].CGColor;
    [_agyOverlay addSubview:_agyLeftCard];
    [_agyLeftCard release];

    _agySessScroll = [[UIScrollView alloc] initWithFrame:CGRectMake(8, 10, leftW - 16, ph - 20)];
    _agySessScroll.backgroundColor = cardBg;
    _agySessScroll.opaque = YES;
    _agySessScroll.delaysContentTouches = NO;
    _agySessScroll.canCancelContentTouches = YES;
    [_agyLeftCard addSubview:_agySessScroll];
    [_agySessScroll release];

    // Slim left rail shown when sidebar is collapsed -> tap to expand!
    _agySlimRailBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _agySlimRailBtn.frame = CGRectMake(18, py, 40, ph);
    _agySlimRailBtn.backgroundColor = cardBg;
    _agySlimRailBtn.layer.cornerRadius = 12.0f;
    _agySlimRailBtn.layer.borderWidth = 1.0f;
    _agySlimRailBtn.layer.borderColor = [UIColor colorWithRed:0.18f green:0.24f blue:0.35f alpha:1.0f].CGColor;
    _agySlimRailBtn.hidden = YES;
    [_agySlimRailBtn addTarget:self action:@selector(onToggleAgySidebar) forControlEvents:UIControlEventTouchDown];
    // Clean minimal 3-bar handle drawn with native UIViews (no emoji!)
    for (int li = 0; li < 3; li++) {
        UIView *bar = [[UIView alloc] initWithFrame:CGRectMake(12, floorf(ph * 0.5f) - 10 + li * 8, 16, 2.5f)];
        bar.backgroundColor = [UIColor colorWithRed:0.31f green:0.76f blue:0.97f alpha:1.0f];
        bar.layer.cornerRadius = 1.2f;
        bar.userInteractionEnabled = NO;
        [_agySlimRailBtn addSubview:bar];
        [bar release];
    }
    [_agyOverlay addSubview:_agySlimRailBtn];

    _agyRightCard = [[UIView alloc] initWithFrame:CGRectMake(rightX, py, rightW, ph)];
    _agyRightCard.backgroundColor = cardBg;
    _agyRightCard.opaque = YES;
    _agyRightCard.layer.cornerRadius = 14.0f;
    _agyRightCard.layer.borderWidth = 1.0f;
    _agyRightCard.layer.borderColor = [UIColor colorWithRed:0.15f green:0.18f blue:0.26f alpha:1.0f].CGColor;
    [_agyOverlay addSubview:_agyRightCard];
    [_agyRightCard release];

    _agyLogHdr = [[UILabel alloc] initWithFrame:CGRectMake(16, 12, rightW - 32, 24)];
    _agyLogHdr.backgroundColor = cardBg;
    _agyLogHdr.opaque = YES;
    _agyLogHdr.font = [UIFont boldSystemFontOfSize:15.0f];
    _agyLogHdr.textColor = [UIColor whiteColor];
    _agyLogHdr.text = @"Live Transcript";
    [_agyRightCard addSubview:_agyLogHdr];
    [_agyLogHdr release];

    _agyWebView = [[UIWebView alloc] initWithFrame:CGRectMake(10, 42, rightW - 20, ph - 42.0f - 58.0f)];
    _agyWebView.backgroundColor = [UIColor colorWithRed:0.035f green:0.047f blue:0.071f alpha:1.0f];
    _agyWebView.opaque = YES;
    _agyWebView.scalesPageToFit = NO;
    if ([_agyWebView respondsToSelector:@selector(scrollView)]) {
        _agyWebView.scrollView.showsHorizontalScrollIndicator = NO;
        _agyWebView.scrollView.alwaysBounceHorizontal = NO;
        _agyWebView.scrollView.bounces = YES;
    }
    [_agyRightCard addSubview:_agyWebView];
    [_agyWebView release];

    _agyInputBar = [[UIView alloc] initWithFrame:CGRectMake(10, ph - 52.0f, rightW - 20, 44.0f)];
    _agyInputBar.backgroundColor = cardBg;
    _agyInputBar.opaque = YES;
    [_agyRightCard addSubview:_agyInputBar];
    [_agyInputBar release];

    CGFloat iw = rightW - 20.0f;
    _agyInputField = [[UITextField alloc] initWithFrame:CGRectMake(0, 3, iw - 92.0f, 38.0f)];
    _agyInputField.backgroundColor = [UIColor colorWithRed:0.045f green:0.055f blue:0.082f alpha:1.0f];
    _agyInputField.textColor = [UIColor whiteColor];
    _agyInputField.font = [UIFont systemFontOfSize:14.5f];
    _agyInputField.placeholder = @"Message Antigravity...";
    _agyInputField.borderStyle = UITextBorderStyleNone;
    _agyInputField.contentVerticalAlignment = UIControlContentVerticalAlignmentCenter;
    _agyInputField.layer.cornerRadius = 9.0f;
    _agyInputField.layer.borderWidth = 1.5f;
    _agyInputField.layer.borderColor = [UIColor colorWithRed:0.20f green:0.26f blue:0.38f alpha:1.0f].CGColor;
    UIView *padV = [[UIView alloc] initWithFrame:CGRectMake(0, 0, 10, 38)];
    _agyInputField.leftView = padV;
    _agyInputField.leftViewMode = UITextFieldViewModeAlways;
    [padV release];
    _agyInputField.returnKeyType = UIReturnKeySend;
    _agyInputField.autocorrectionType = UITextAutocorrectionTypeNo;
    _agyInputField.delegate = self;
    [_agyInputBar addSubview:_agyInputField];
    [_agyInputField release];

    _agySendBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _agySendBtn.frame = CGRectMake(iw - 84.0f, 3, 84.0f, 38.0f);
    _agySendBtn.backgroundColor = [UIColor colorWithRed:0.18f green:0.48f blue:0.94f alpha:1.0f];
    _agySendBtn.layer.cornerRadius = 9.0f;
    _agySendBtn.titleLabel.font = [UIFont boldSystemFontOfSize:14.0f];
    [_agySendBtn setTitle:@"Send" forState:UIControlStateNormal];
    [_agySendBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [_agySendBtn addTarget:self action:@selector(onAgySendTap) forControlEvents:UIControlEventTouchDown];
    [_agyInputBar addSubview:_agySendBtn];

    [[NSNotificationCenter defaultCenter] removeObserver:self name:UIKeyboardWillShowNotification object:nil];
    [[NSNotificationCenter defaultCenter] removeObserver:self name:UIKeyboardWillHideNotification object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onKeyboardWillShow:) name:UIKeyboardWillShowNotification object:nil];
    [[NSNotificationCenter defaultCenter] addObserver:self selector:@selector(onKeyboardWillHide:) name:UIKeyboardWillHideNotification object:nil];
}

- (void)onToggleAgySidebar {
    _agySidebarCollapsed = !_agySidebarCollapsed;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;
    CGFloat py = 72.0f;
    CGFloat ph = h - py - 18.0f;
    CGFloat leftW = _agySidebarCollapsed ? 40.0f : 344.0f;
    CGFloat rightX = 18.0f + leftW + 12.0f;
    CGFloat rightW = w - rightX - 18.0f;
    CGFloat iw = rightW - 20.0f;

    _agyLeftCard.hidden = _agySidebarCollapsed;
    _agySlimRailBtn.hidden = !_agySidebarCollapsed;
    [_agyCollapseBtn setTitle:(_agySidebarCollapsed ? @"List" : @"Hide") forState:UIControlStateNormal];

    _agyRightCard.frame = CGRectMake(rightX, py, rightW, ph);
    _agyLogHdr.frame = CGRectMake(16, 12, rightW - 32, 24);
    _agyWebView.frame = CGRectMake(10, 42, iw, ph - 42.0f - 58.0f);
    _agyInputBar.frame = CGRectMake(10, ph - 52.0f, iw, 44.0f);
    _agyInputField.frame = CGRectMake(0, 3, iw - 92.0f, 38.0f);
    _agySendBtn.frame = CGRectMake(iw - 84.0f, 3, 84.0f, 38.0f);
    int ww = (int)iw;
    NSString *js = [NSString stringWithFormat:@"document.documentElement.style.width='%dpx';document.documentElement.style.maxWidth='%dpx';document.body.style.width='%dpx';document.body.style.maxWidth='%dpx';window.scrollTo(0,window.pageYOffset);", ww, ww, ww, ww];
    [_agyWebView stringByEvaluatingJavaScriptFromString:js];
}

- (void)onAgySendTap {
    NSString *txt = [_agyInputField.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (!txt || [txt length] == 0) return;
    NSString *cid = (_agySelectedId && [_agySelectedId length] > 0) ? _agySelectedId : @"NEW";
    NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:cid, @"id", txt, @"text", nil];
    NSData *jd = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
    if (jd && [jd length] > 0) {
        [self sendFrameType:MSG_AGY_SEND payload:[jd bytes] length:(uint32_t)[jd length]];
    }
    _agyInputField.text = @"";
    [_agyInputField resignFirstResponder];
}

- (void)rebuildAgySessionsUI {
    if (!_agySessScroll) return;
    for (UIView *v in [_agySessScroll subviews]) [v removeFromSuperview];
    CGFloat sw = _agySessScroll.bounds.size.width;
    if (![_agySessions isKindOfClass:[NSArray class]] || [_agySessions count] == 0) {
        UILabel *em = [[UILabel alloc] initWithFrame:CGRectMake(10, 80, sw - 20, 40)];
        em.backgroundColor = _agySessScroll.backgroundColor;
        em.opaque = YES;
        em.textAlignment = NSTextAlignmentCenter;
        em.font = [UIFont systemFontOfSize:14.0f];
        em.textColor = [UIColor colorWithRed:0.55f green:0.62f blue:0.74f alpha:1.0f];
        em.text = @"No sessions found";
        [_agySessScroll addSubview:em];
        [em release];
        _agySessScroll.contentSize = CGSizeMake(sw, _agySessScroll.bounds.size.height);
        return;
    }

    UIColor *selBg = [UIColor colorWithRed:0.12f green:0.20f blue:0.34f alpha:1.0f];
    UIColor *rowA = [UIColor colorWithRed:0.095f green:0.112f blue:0.158f alpha:1.0f];
    UIColor *rowB = [UIColor colorWithRed:0.082f green:0.096f blue:0.136f alpha:1.0f];
    CGFloat rowH = 62.0f;
    NSInteger n = (NSInteger)[_agySessions count];

    for (NSInteger i = 0; i < n; i++) {
        NSDictionary *s = [_agySessions objectAtIndex:i];
        NSString *sid = [s objectForKey:@"id"] ?: @"";
        NSString *title = [s objectForKey:@"title"] ?: @"(untitled)";
        NSString *status = [s objectForKey:@"status"] ?: @"idle";
        NSString *mod = [s objectForKey:@"modified"] ?: @"";
        BOOL isAct = [status isEqualToString:@"active"];
        BOOL isPin = [[s objectForKey:@"pinned"] boolValue];
        BOOL isSel = (_agySelectedId && [sid isEqualToString:_agySelectedId]);
        UIColor *rbg = isSel ? selBg : ((i % 2 == 0) ? rowA : rowB);

        UIButton *row = [UIButton buttonWithType:UIButtonTypeCustom];
        row.frame = CGRectMake(0, i * rowH, sw, rowH - 2.0f);
        row.backgroundColor = rbg;
        row.opaque = YES;
        row.tag = i;
        [row addTarget:self action:@selector(onTapAgySession:) forControlEvents:UIControlEventTouchUpInside];

        UILongPressGestureRecognizer *lp = [[UILongPressGestureRecognizer alloc] initWithTarget:self action:@selector(onLongPressAgySession:)];
        lp.minimumPressDuration = 0.45;
        [row addGestureRecognizer:lp];
        [lp release];

        if (isSel) {
            UIView *accentBar = [[UIView alloc] initWithFrame:CGRectMake(0, 6, 3.5f, rowH - 14.0f)];
            accentBar.backgroundColor = [UIColor colorWithRed:0.22f green:0.74f blue:0.97f alpha:1.0f];
            accentBar.opaque = YES;
            accentBar.userInteractionEnabled = NO;
            [row addSubview:accentBar];
            [accentBar release];
        }

        UIView *dot = [[UIView alloc] initWithFrame:CGRectMake(10, 14, 10, 10)];
        dot.backgroundColor = isAct
            ? [UIColor colorWithRed:0.20f green:0.83f blue:0.60f alpha:1.0f]
            : [UIColor colorWithRed:0.40f green:0.46f blue:0.56f alpha:1.0f];
        dot.layer.cornerRadius = 5.0f;
        dot.userInteractionEnabled = NO;
        [row addSubview:dot];
        [dot release];

        UILabel *tl = [[UILabel alloc] initWithFrame:CGRectMake(26, 7, sw - (isPin ? 72 : 34), 22)];
        tl.backgroundColor = rbg;
        tl.opaque = YES;
        tl.font = [UIFont boldSystemFontOfSize:14.0f];
        tl.textColor = [UIColor whiteColor];
        tl.text = title;
        tl.userInteractionEnabled = NO;
        [row addSubview:tl];
        [tl release];

        if (isPin) {
            UILabel *pb = [[UILabel alloc] initWithFrame:CGRectMake(sw - 42, 9, 34, 18)];
            pb.backgroundColor = [UIColor colorWithRed:0.28f green:0.22f blue:0.08f alpha:1.0f];
            pb.opaque = YES;
            pb.textAlignment = NSTextAlignmentCenter;
            pb.font = [UIFont boldSystemFontOfSize:10.0f];
            pb.textColor = [UIColor colorWithRed:0.98f green:0.80f blue:0.28f alpha:1.0f];
            pb.text = @"PIN";
            pb.userInteractionEnabled = NO;
            [row addSubview:pb];
            [pb release];
        }

        UILabel *sl = [[UILabel alloc] initWithFrame:CGRectMake(26, 32, sw - 34, 18)];
        sl.backgroundColor = rbg;
        sl.opaque = YES;
        sl.font = [UIFont systemFontOfSize:11.5f];
        sl.textColor = isAct
            ? [UIColor colorWithRed:0.20f green:0.83f blue:0.60f alpha:1.0f]
            : [UIColor colorWithRed:0.52f green:0.58f blue:0.70f alpha:1.0f];
        sl.text = [NSString stringWithFormat:@"%@  ·  %@", [status uppercaseString], mod];
        sl.userInteractionEnabled = NO;
        [row addSubview:sl];
        [sl release];

        [_agySessScroll addSubview:row];
    }
    _agySessScroll.contentSize = CGSizeMake(sw, MAX(n * rowH, _agySessScroll.bounds.size.height));
}

- (void)onNewAgySessionTap {
    [_agySelectedId release];
    _agySelectedId = [@"NEW" retain];
    _agyLastHtmlHash = 0;
    _agyLogHdr.text = @"New Conversation";
    if (_agyStopBtn) _agyStopBtn.hidden = YES;
    int ww = (int)_agyWebView.bounds.size.width;
    if (ww < 300) ww = 620;
    NSString *html = [NSString stringWithFormat:
        @"<html><body style='width:%dpx;max-width:%dpx;overflow-x:hidden;background:#090c12;color:#8fa0b8;font-family:-apple-system,sans-serif;text-align:center;margin:60px 0 0;padding:0 20px;box-sizing:border-box;'>"
        @"<div style='font-size:17px;color:#e6edf8;font-weight:700;margin-bottom:8px;'>New Antigravity Session</div>"
        @"<div>Type your prompt below and tap Send to start a new conversation.</div></body></html>", ww, ww];
    [_agyWebView loadHTMLString:html baseURL:nil];
    [self rebuildAgySessionsUI];
    [_agyInputField becomeFirstResponder];
}

- (void)onStopAgySessionTap {
    if (!_agySelectedId || [_agySelectedId length] == 0) return;
    NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:_agySelectedId, @"id", @"stop", @"action", nil];
    NSData *jd = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
    if (jd && [jd length] > 0) {
        [self sendFrameType:MSG_AGY_ACTION payload:[jd bytes] length:(uint32_t)[jd length]];
    }
}

- (void)onLongPressAgySession:(UILongPressGestureRecognizer *)gr {
    if (gr.state != UIGestureRecognizerStateBegan) return;
    NSInteger idx = gr.view.tag;
    if (![_agySessions isKindOfClass:[NSArray class]] || idx < 0 || idx >= (NSInteger)[_agySessions count]) return;
    NSDictionary *s = [_agySessions objectAtIndex:idx];
    NSString *sid = [s objectForKey:@"id"];
    if (![sid isKindOfClass:[NSString class]] || [sid length] == 0) return;
    [_agyMenuConvId release];
    _agyMenuConvId = [sid retain];
    _agyMenuIsPinned = [[s objectForKey:@"pinned"] boolValue];
    _agyMenuIsActive = [[s objectForKey:@"status"] isEqualToString:@"active"];
    NSString *title = [s objectForKey:@"title"] ?: @"Conversation";
    [_agyMenuTitle release];
    _agyMenuTitle = [title retain];
    NSString *pinTitle = _agyMenuIsPinned ? @"Unpin" : @"Pin to Top";
    UIActionSheet *sheet = nil;
    if (_agyMenuIsActive) {
        sheet = [[UIActionSheet alloc] initWithTitle:title
                                            delegate:self
                                   cancelButtonTitle:@"Cancel"
                              destructiveButtonTitle:@"Delete Conversation"
                                   otherButtonTitles:pinTitle, @"Rename", @"Stop Session", nil];
    } else {
        sheet = [[UIActionSheet alloc] initWithTitle:title
                                            delegate:self
                                   cancelButtonTitle:@"Cancel"
                              destructiveButtonTitle:@"Delete Conversation"
                                   otherButtonTitles:pinTitle, @"Rename", nil];
    }
    sheet.actionSheetStyle = UIActionSheetStyleBlackTranslucent;
    [sheet showFromRect:gr.view.bounds inView:gr.view animated:YES];
    [sheet release];
}

- (void)actionSheet:(UIActionSheet *)actionSheet clickedButtonAtIndex:(NSInteger)buttonIndex {
    if (!_agyMenuConvId || [_agyMenuConvId length] == 0) return;
    if (buttonIndex == actionSheet.destructiveButtonIndex) {
        // Confirm before permanently deleting!
        NSString *msg = [NSString stringWithFormat:@"Permanently delete \"%@\"?", _agyMenuTitle ?: @"this conversation"];
        UIAlertView *av = [[UIAlertView alloc] initWithTitle:@"Delete Conversation"
                                                     message:msg
                                                    delegate:self
                                           cancelButtonTitle:@"Cancel"
                                           otherButtonTitles:@"Delete", nil];
        av.tag = 2;
        [av show];
        [av release];
        return;
    }
    if (buttonIndex == actionSheet.firstOtherButtonIndex + 1) {
        // Rename prompt
        UIAlertView *av = [[UIAlertView alloc] initWithTitle:@"Rename Conversation"
                                                     message:nil
                                                    delegate:self
                                           cancelButtonTitle:@"Cancel"
                                           otherButtonTitles:@"Save", nil];
        av.tag = 1;
        av.alertViewStyle = UIAlertViewStylePlainTextInput;
        UITextField *tf = [av textFieldAtIndex:0];
        tf.text = _agyMenuTitle ?: @"";
        tf.placeholder = @"New conversation title";
        [av show];
        [av release];
        return;
    }
    NSString *act = nil;
    if (buttonIndex == actionSheet.firstOtherButtonIndex) {
        act = _agyMenuIsPinned ? @"unpin" : @"pin";
    } else if (_agyMenuIsActive && buttonIndex == actionSheet.firstOtherButtonIndex + 2) {
        act = @"stop";
    }
    if (act) {
        NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:_agyMenuConvId, @"id", act, @"action", nil];
        NSData *jd = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
        if (jd && [jd length] > 0) {
            [self sendFrameType:MSG_AGY_ACTION payload:[jd bytes] length:(uint32_t)[jd length]];
        }
    }
    [_agyMenuConvId release];
    _agyMenuConvId = nil;
}

- (void)alertView:(UIAlertView *)alertView clickedButtonAtIndex:(NSInteger)buttonIndex {
    if (buttonIndex == 1 && _agyMenuConvId && [_agyMenuConvId length] > 0) {
        if (alertView.tag == 2) {
            // Confirmed delete
            NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:
                _agyMenuConvId, @"id",
                @"delete", @"action", nil];
            NSData *jd = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
            if (jd && [jd length] > 0) {
                [self sendFrameType:MSG_AGY_ACTION payload:[jd bytes] length:(uint32_t)[jd length]];
            }
        } else if (alertView.tag == 1) {
            // Rename
            UITextField *tf = [alertView textFieldAtIndex:0];
            NSString *newTitle = [tf.text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
            if (newTitle && [newTitle length] > 0) {
                NSDictionary *payload = [NSDictionary dictionaryWithObjectsAndKeys:
                    _agyMenuConvId, @"id",
                    @"rename", @"action",
                    newTitle, @"title", nil];
                NSData *jd = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
                if (jd && [jd length] > 0) {
                    [self sendFrameType:MSG_AGY_ACTION payload:[jd bytes] length:(uint32_t)[jd length]];
                }
            }
        }
    }
    [_agyMenuConvId release];
    _agyMenuConvId = nil;
}

- (void)onTapAgySession:(UIButton *)sender {
    NSInteger idx = sender.tag;
    if (![_agySessions isKindOfClass:[NSArray class]] || idx < 0 || idx >= (NSInteger)[_agySessions count]) return;
    NSDictionary *s = [_agySessions objectAtIndex:idx];
    NSString *sid = [s objectForKey:@"id"];
    if (![sid isKindOfClass:[NSString class]] || [sid length] == 0) return;
    [_agySelectedId release];
    _agySelectedId = [sid retain];
    _agyLastHtmlHash = 0;
    _agyLogHdr.text = [s objectForKey:@"title"] ?: @"Live Transcript";
    [_agyWebView loadHTMLString:@"<html><body style='background:#0b0e14;color:#64748b;font-family:sans-serif;text-align:center;margin-top:40px;'>Loading...</body></html>" baseURL:nil];
    [self rebuildAgySessionsUI];
    NSData *d = [sid dataUsingEncoding:NSUTF8StringEncoding];
    [self sendFrameType:MSG_AGY_SELECT payload:[d bytes] length:(uint32_t)[d length]];
}

- (void)onRefreshAgySessions {
    NSString *sel = (_agySelectedId && [_agySelectedId length] > 0) ? _agySelectedId : @"AUTO";
    NSData *d = [sel dataUsingEncoding:NSUTF8StringEncoding];
    [self sendFrameType:MSG_AGY_SELECT payload:[d bytes] length:(uint32_t)[d length]];
}

- (void)openAgySessionsOverlay {
    [self buildAgyOverlayIfNeeded];
    _agyOverlay.hidden = NO;
    [self.view bringSubviewToFront:_agyOverlay];
    [self onRefreshAgySessions];
}

- (void)onCloseAgyOverlay {
    if (_agyInputField) [_agyInputField resignFirstResponder];
    if (_agyOverlay) _agyOverlay.hidden = YES;
    [self sendFrameType:MSG_AGY_SELECT payload:NULL length:0];
}

// ---------------------------------------------------------------------------
// Full-Screen PC Screen Preview Overlay (0% PC CPU when closed!)
// ---------------------------------------------------------------------------
- (void)buildScreenPreviewOverlayIfNeeded {
    if (_scrPrevOverlay) return;
    CGFloat w = self.view.bounds.size.width;
    CGFloat h = self.view.bounds.size.height;

    _scrPrevOverlay = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, h)];
    _scrPrevOverlay.backgroundColor = [UIColor colorWithRed:0.025f green:0.032f blue:0.048f alpha:1.0f];
    _scrPrevOverlay.opaque = YES;
    _scrPrevOverlay.hidden = YES;
    _scrPrevOverlay.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [self.view insertSubview:_scrPrevOverlay belowSubview:_dimmerView];
    [_scrPrevOverlay release];

    UIView *hdr = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, 46)];
    hdr.backgroundColor = [UIColor colorWithRed:0.055f green:0.068f blue:0.098f alpha:1.0f];
    hdr.opaque = YES;
    [_scrPrevOverlay addSubview:hdr];
    [hdr release];

    _scrPrevTitleLbl = [[UILabel alloc] initWithFrame:CGRectMake(18, 8, 430, 30)];
    _scrPrevTitleLbl.backgroundColor = hdr.backgroundColor;
    _scrPrevTitleLbl.opaque = YES;
    _scrPrevTitleLbl.font = [UIFont boldSystemFontOfSize:14.0f];
    _scrPrevTitleLbl.textColor = [UIColor colorWithRed:0.86f green:0.90f blue:0.97f alpha:1.0f];
    _scrPrevTitleLbl.text = @"Direct Touch  ·  Tap = Click  ·  2-Finger = Right Click";
    [hdr addSubview:_scrPrevTitleLbl];
    [_scrPrevTitleLbl release];

    _scrKbdBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    _scrKbdBtn.frame = CGRectMake(w - 426, 7, 102, 32);
    _scrKbdBtn.backgroundColor = [UIColor colorWithRed:0.13f green:0.17f blue:0.25f alpha:1.0f];
    _scrKbdBtn.layer.cornerRadius = 16.0f;
    _scrKbdBtn.layer.borderWidth = 1.0f;
    _scrKbdBtn.layer.borderColor = [UIColor colorWithRed:0.25f green:0.32f blue:0.46f alpha:1.0f].CGColor;
    _scrKbdBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
    [_scrKbdBtn setTitle:@"Keyboard" forState:UIControlStateNormal];
    [_scrKbdBtn setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
    [_scrKbdBtn addTarget:self action:@selector(onToggleScreenKeyboard) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:_scrKbdBtn];

    _scrKeyField = [[UITextField alloc] initWithFrame:CGRectMake(-200, 0, 100, 30)];
    _scrKeyField.text = @" ";
    _scrKeyField.autocorrectionType = UITextAutocorrectionTypeNo;
    _scrKeyField.autocapitalizationType = UITextAutocapitalizationTypeNone;
    _scrKeyField.returnKeyType = UIReturnKeySend;
    _scrKeyField.delegate = self;
    UIView *accBar = [[UIView alloc] initWithFrame:CGRectMake(0, 0, w, 40)];
    accBar.backgroundColor = [UIColor colorWithRed:0.06f green:0.075f blue:0.11f alpha:1.0f];
    accBar.opaque = YES;
    NSArray *qLabels = [NSArray arrayWithObjects:@"Esc", @"Tab", @"Del", @"Enter", @"Hide", nil];
    for (int qi = 0; qi < (int)[qLabels count]; qi++) {
        UIButton *qb = [UIButton buttonWithType:UIButtonTypeCustom];
        CGFloat qx = (qi == 4) ? (w - 94.0f) : (12.0f + qi * 86.0f);
        qb.frame = CGRectMake(qx, 5, 78, 30);
        qb.backgroundColor = (qi == 4)
            ? [UIColor colorWithRed:0.55f green:0.16f blue:0.20f alpha:1.0f]
            : [UIColor colorWithRed:0.14f green:0.18f blue:0.27f alpha:1.0f];
        qb.layer.cornerRadius = 15.0f;
        qb.titleLabel.font = [UIFont boldSystemFontOfSize:13.0f];
        [qb setTitle:[qLabels objectAtIndex:qi] forState:UIControlStateNormal];
        [qb setTitleColor:[UIColor whiteColor] forState:UIControlStateNormal];
        qb.tag = qi;
        [qb addTarget:self action:@selector(onScreenQuickKeyTap:) forControlEvents:UIControlEventTouchDown];
        [accBar addSubview:qb];
    }
    _scrKeyField.inputAccessoryView = accBar;
    [accBar release];
    [_scrPrevOverlay addSubview:_scrKeyField];
    [_scrKeyField release];

    _scrDirectMode = YES;
    _scrModeLbl = [[UILabel alloc] initWithFrame:CGRectMake(w - 310, 8, 118, 30)];
    _scrModeLbl.backgroundColor = hdr.backgroundColor;
    _scrModeLbl.opaque = YES;
    _scrModeLbl.textAlignment = NSTextAlignmentRight;
    _scrModeLbl.font = [UIFont boldSystemFontOfSize:13.5f];
    _scrModeLbl.textColor = [UIColor colorWithRed:0.20f green:0.83f blue:0.60f alpha:1.0f];
    _scrModeLbl.text = @"Direct Touch";
    [hdr addSubview:_scrModeLbl];
    [_scrModeLbl release];

    _scrModeTrack = [UIButton buttonWithType:UIButtonTypeCustom];
    _scrModeTrack.frame = CGRectMake(w - 184, 9, 54, 28);
    _scrModeTrack.backgroundColor = [UIColor colorWithRed:0.13f green:0.62f blue:0.42f alpha:1.0f];
    _scrModeTrack.layer.cornerRadius = 14.0f;
    _scrModeTrack.layer.borderWidth = 1.0f;
    _scrModeTrack.layer.borderColor = [UIColor colorWithRed:0.25f green:0.85f blue:0.60f alpha:0.6f].CGColor;
    [_scrModeTrack addTarget:self action:@selector(onToggleScreenInputMode) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:_scrModeTrack];

    _scrModeThumb = [[UIView alloc] initWithFrame:CGRectMake(28, 3, 22, 22)];
    _scrModeThumb.backgroundColor = [UIColor whiteColor];
    _scrModeThumb.layer.cornerRadius = 11.0f;
    _scrModeThumb.userInteractionEnabled = NO;
    [_scrModeTrack addSubview:_scrModeThumb];
    [_scrModeThumb release];

    UIButton *cBtn = [UIButton buttonWithType:UIButtonTypeCustom];
    cBtn.frame = CGRectMake(w - 114, 7, 96, 32);
    cBtn.backgroundColor = [UIColor colorWithRed:0.65f green:0.16f blue:0.20f alpha:1.0f];
    cBtn.layer.cornerRadius = 16.0f;
    cBtn.titleLabel.font = [UIFont boldSystemFontOfSize:13.5f];
    [cBtn setTitle:@"Close" forState:UIControlStateNormal];
    [cBtn addTarget:self action:@selector(onCloseScreenPreview) forControlEvents:UIControlEventTouchDown];
    [hdr addSubview:cBtn];

    CGRect imgFrame = CGRectMake(0, 46, w, h - 46);
    _scrPrevIV = [[UIImageView alloc] initWithFrame:imgFrame];
    _scrPrevIV.backgroundColor = [UIColor blackColor];
    _scrPrevIV.opaque = YES;
    _scrPrevIV.contentMode = UIViewContentModeScaleAspectFit;
    [_scrPrevOverlay addSubview:_scrPrevIV];
    [_scrPrevIV release];

    _scrTouchView = [[ScreenTouchView alloc] initWithFrame:imgFrame];
    _scrTouchView.imageView = _scrPrevIV;
    _scrTouchView.directMode = _scrDirectMode;
    _scrTouchView.target = self;
    _scrTouchView.action = @selector(onScreenTouchEvent:);
    [_scrPrevOverlay addSubview:_scrTouchView];
    [_scrTouchView release];
}

- (void)onToggleScreenInputMode {
    _scrDirectMode = !_scrDirectMode;
    if (_scrTouchView) _scrTouchView.directMode = _scrDirectMode;
    [UIView animateWithDuration:0.18 animations:^{
        if (_scrDirectMode) {
            _scrModeThumb.frame = CGRectMake(28, 3, 22, 22);
            _scrModeTrack.backgroundColor = [UIColor colorWithRed:0.13f green:0.62f blue:0.42f alpha:1.0f];
            _scrModeTrack.layer.borderColor = [UIColor colorWithRed:0.25f green:0.85f blue:0.60f alpha:0.6f].CGColor;
        } else {
            _scrModeThumb.frame = CGRectMake(4, 3, 22, 22);
            _scrModeTrack.backgroundColor = [UIColor colorWithRed:0.16f green:0.36f blue:0.72f alpha:1.0f];
            _scrModeTrack.layer.borderColor = [UIColor colorWithRed:0.32f green:0.62f blue:0.96f alpha:0.6f].CGColor;
        }
    }];
    if (_scrDirectMode) {
        _scrModeLbl.text = @"Direct Touch";
        _scrModeLbl.textColor = [UIColor colorWithRed:0.20f green:0.83f blue:0.60f alpha:1.0f];
        _scrPrevTitleLbl.text = @"Direct Touch  ·  Tap = Click  ·  Drag = Move  ·  2-Finger = Right Click";
    } else {
        _scrModeLbl.text = @"Trackpad";
        _scrModeLbl.textColor = [UIColor colorWithRed:0.38f green:0.74f blue:0.98f alpha:1.0f];
        _scrPrevTitleLbl.text = @"Trackpad Mode  ·  Drag = Move  ·  Tap = Click  ·  2-Finger = Right Click";
    }
}

- (void)onScreenTouchEvent:(ScreenTouchView *)stv {
    uint8_t buf[5];
    buf[0] = stv.lastKind;
    buf[1] = (uint8_t)((stv.lastNX >> 8) & 0xFF);
    buf[2] = (uint8_t)(stv.lastNX & 0xFF);
    buf[3] = (uint8_t)((stv.lastNY >> 8) & 0xFF);
    buf[4] = (uint8_t)(stv.lastNY & 0xFF);
    [self sendFrameType:MSG_SCREEN_TOUCH payload:buf length:5];
}

- (void)openScreenPreviewOverlay {
    [self buildScreenPreviewOverlayIfNeeded];
    _scrFrameBusy = 0;
    _scrPrevOverlay.hidden = NO;
    [self.view bringSubviewToFront:_scrPrevOverlay];
}

- (void)onToggleScreenKeyboard {
    if (!_scrKeyField) return;
    if ([_scrKeyField isFirstResponder]) {
        [_scrKeyField resignFirstResponder];
        _scrKbdBtn.backgroundColor = [UIColor colorWithRed:0.13f green:0.17f blue:0.25f alpha:1.0f];
    } else {
        _scrKeyField.text = @" ";
        [_scrKeyField becomeFirstResponder];
        _scrKbdBtn.backgroundColor = [UIColor colorWithRed:0.16f green:0.42f blue:0.85f alpha:1.0f];
    }
}

- (void)onScreenQuickKeyTap:(UIButton *)sender {
    if (sender.tag == 4) {
        if (_scrKeyField) [_scrKeyField resignFirstResponder];
        if (_scrKbdBtn) _scrKbdBtn.backgroundColor = [UIColor colorWithRed:0.13f green:0.17f blue:0.25f alpha:1.0f];
        return;
    }
    char ch = 0;
    if (sender.tag == 0) ch = '\x1b';
    else if (sender.tag == 1) ch = '\t';
    else if (sender.tag == 2) ch = '\x7f';
    else if (sender.tag == 3) ch = '\n';
    if (ch) [self sendFrameType:MSG_SCREEN_KEY payload:&ch length:1];
}

- (void)onCloseScreenPreview {
    _scrFrameBusy = 0;
    if (_scrKeyField) [_scrKeyField resignFirstResponder];
    if (_scrKbdBtn) _scrKbdBtn.backgroundColor = [UIColor colorWithRed:0.13f green:0.17f blue:0.25f alpha:1.0f];
    if (_scrPrevOverlay) _scrPrevOverlay.hidden = YES;
    _scrPrevIV.image = nil;
    [self sendFrameType:MSG_SCREEN_CTRL payload:NULL length:0];
}

- (void)onCustomBtnTap:(UIButton *)sender {
    NSArray *pages = [_config objectForKey:@"pages"];
    if ([pages isKindOfClass:[NSArray class]] && _currentPage < (NSInteger)[pages count]) {
        NSArray *btns = [[pages objectAtIndex:_currentPage] objectForKey:@"buttons"];
        if ([btns isKindOfClass:[NSArray class]] && sender.tag >= 0 && sender.tag < (NSInteger)[btns count]) {
            NSDictionary *bc = [btns objectAtIndex:sender.tag];
            if ([bc isKindOfClass:[NSDictionary class]]) {
                NSString *wk = [bc objectForKey:@"widget"];
                if ([wk isKindOfClass:[NSString class]] && [wk length] > 0) {
                    [self openMonitoringDetailForIndex:sender.tag];
                    return;
                }
            }
        }
    }
    uint8_t payload[2] = { (uint8_t)_currentPage, (uint8_t)sender.tag };
    [self sendFrameType:MSG_TRIGGER payload:payload length:2];
}

- (void)stopVolumeRepeat {
    if (_volRepeatTimer) {
        [_volRepeatTimer invalidate];
        [_volRepeatTimer release];
        _volRepeatTimer = nil;
    }
    _volRepeatStarted = NO;
}

- (void)onVolumeRepeatTick:(NSTimer *)timer {
    if (!_volRepeatStarted) {
        _volRepeatStarted = YES;
        [_volRepeatTimer invalidate];
        [_volRepeatTimer release];
        _volRepeatTimer = [[NSTimer scheduledTimerWithTimeInterval:0.09
                                                            target:self
                                                          selector:@selector(onVolumeRepeatTick:)
                                                          userInfo:nil
                                                           repeats:YES] retain];
    }
    int8_t delta = _volRepeatDelta;
    [self sendFrameType:MSG_VOLUME payload:&delta length:1];
}

- (void)onVolumeBtnDown:(UIButton *)sender {
    [self stopVolumeRepeat];
    sender.backgroundColor = [UIColor colorWithRed:0.94f green:0.53f blue:0.24f alpha:1.0f];
    _volRepeatDelta = (int8_t)sender.tag;
    _volRepeatStarted = NO;
    // Instant single-tap step (+/-2%)
    int8_t delta = _volRepeatDelta;
    [self sendFrameType:MSG_VOLUME payload:&delta length:1];
    // After 0.28s hold, start continuous ramping every 0.09s
    _volRepeatTimer = [[NSTimer scheduledTimerWithTimeInterval:0.28
                                                        target:self
                                                      selector:@selector(onVolumeRepeatTick:)
                                                      userInfo:nil
                                                       repeats:NO] retain];
}

- (void)onVolumeBtnUp:(UIButton *)sender {
    sender.backgroundColor = [UIColor colorWithRed:0.16f green:0.20f blue:0.26f alpha:1.0f];
    [self stopVolumeRepeat];
}

// ---------------------------------------------------------------------------
// Incoming Frame Handlers
// ---------------------------------------------------------------------------
- (void)applyIpadSettings {
    NSDictionary *st = [_config objectForKey:@"ipadSettings"];
    if (![st isKindOfClass:[NSDictionary class]]) return;

    BOOL showTop = ([st objectForKey:@"showTopBar"] == nil) ? YES : [[st objectForKey:@"showTopBar"] boolValue];
    BOOL showBatt = ([st objectForKey:@"showBattery"] == nil) ? YES : [[st objectForKey:@"showBattery"] boolValue];
    BOOL showClk = ([st objectForKey:@"showClockBtn"] == nil) ? YES : [[st objectForKey:@"showClockBtn"] boolValue];
    BOOL showVol = ([st objectForKey:@"showVolumeBar"] == nil) ? YES : [[st objectForKey:@"showVolumeBar"] boolValue];
    BOOL showTab = ([st objectForKey:@"showTabBar"] == nil) ? YES : [[st objectForKey:@"showTabBar"] boolValue];
    BOOL showCtrl = ([st objectForKey:@"showControlsBtn"] == nil) ? YES : [[st objectForKey:@"showControlsBtn"] boolValue];
    BOOL showSH = ([st objectForKey:@"showSmartHomeBtn"] == nil) ? YES : [[st objectForKey:@"showSmartHomeBtn"] boolValue];
    BOOL keepAwake = ([st objectForKey:@"keepAwake"] == nil) ? YES : [[st objectForKey:@"keepAwake"] boolValue];

    _topHeader.hidden = !showTop;
    _battLabel.hidden = !showBatt;
    _battShell.hidden = !showBatt;
    _battTip.hidden = !showBatt;
    _clockBtn.hidden = !showClk;
    _volBox.hidden = !showVol;
    _pillTrack.hidden = !showTab;
    _screenBtn.hidden = !showCtrl;
    _smartHomeBtn.hidden = !showSH;
    [UIApplication sharedApplication].idleTimerDisabled = keepAwake;

    if ([st objectForKey:@"brightness"] != nil) {
        CGFloat br = [[st objectForKey:@"brightness"] floatValue];
        if (br < 10.0f) br = 10.0f;
        if (br > 100.0f) br = 100.0f;
        CGFloat dim = (100.0f - br) / 100.0f * 0.88f;
        _dimmerView.alpha = dim;
        _dimmerView.hidden = (dim <= 0.01f);
    }
}

- (void)handleIncomingConfig:(NSDictionary *)parsed {
    [_config release];
    _config = [parsed retain];
    NSDictionary *od = [_config objectForKey:@"opendeck"];
    BOOL odSizeChanged = NO;
    if ([od isKindOfClass:[NSDictionary class]]) {
        NSInteger r = [[od objectForKey:@"rows"] integerValue];
        NSInteger c = [[od objectForKey:@"columns"] integerValue];
        if (r > 0 && r != _odRows) { _odRows = r; odSizeChanged = YES; }
        if (c > 0 && c != _odCols) { _odCols = c; odSizeChanged = YES; }
    }
    [self applyIpadSettings];
    [self rebuildPillButtons];
    if (odSizeChanged) [self rebuildOpenDeckView];
    [self rebuildMonitoringView];
}

- (void)handleIncomingWidgets:(NSDictionary *)parsed {
    NSDictionary *w = [parsed objectForKey:@"widgets"];
    if ([w isKindOfClass:[NSDictionary class]]) {
        [_widgets release];
        _widgets = [w retain];
    }
    NSArray *clip = [parsed objectForKey:@"clipboard"];
    if ([clip isKindOfClass:[NSArray class]] && ![clip isEqualToArray:_clipboardItems]) {
        [_clipboardItems release];
        _clipboardItems = [clip retain];
        if (_clipBackdrop && !_clipBackdrop.hidden) {
            [self rebuildClipboardListUI];
        }
    }
    NSArray *sinks = [parsed objectForKey:@"audioSinks"];
    if ([sinks isKindOfClass:[NSArray class]] && ![sinks isEqualToArray:_audioSinks]) {
        [_audioSinks release];
        _audioSinks = [sinks retain];
        [self rebuildAudioSinksUI];
    }
    NSArray *mApps = [parsed objectForKey:@"mixerApps"];
    if ([mApps isKindOfClass:[NSArray class]] && ![mApps isEqualToArray:_mixerApps]) {
        [_mixerApps release];
        _mixerApps = [mApps retain];
        [self rebuildMixerAppsUI];
    }
    NSDictionary *dv = [parsed objectForKey:@"discordVoice"];
    if ([dv isKindOfClass:[NSDictionary class]] && ![dv isEqualToDictionary:_discordVoice]) {
        [_discordVoice release];
        _discordVoice = [dv retain];
        [self rebuildDiscordVoiceUI];
    }
    NSDictionary *np = [parsed objectForKey:@"nowPlaying"];
    if ([np isKindOfClass:[NSDictionary class]] && ![np isEqualToDictionary:_nowPlaying]) {
        [_nowPlaying release];
        _nowPlaying = [np retain];
        NSString *t = [np objectForKey:@"title"];
        NSString *a = [np objectForKey:@"artist"];
        _npTitleLabel.text = ([t isKindOfClass:[NSString class]] && [t length] > 0) ? t : @"Cider 4";
        _npArtistLabel.text = ([a isKindOfClass:[NSString class]] && [a length] > 0) ? a : @"Paused";
    }
    NSDictionary *sh = [parsed objectForKey:@"smartHome"];
    if ([sh isKindOfClass:[NSDictionary class]] && ![sh isEqualToDictionary:_smartHome]) {
        [_smartHome release];
        _smartHome = [sh retain];
        if (_smartHomeOverlay && !_smartHomeOverlay.hidden) {
            [self rebuildSmartHomeUI];
        }
    }
    NSDictionary *ts = [parsed objectForKey:@"toggleStates"];
    BOOL toggleChanged = (ts && ![ts isEqualToDictionary:_toggleStates]);
    if ([ts isKindOfClass:[NSDictionary class]]) {
        [_toggleStates release];
        _toggleStates = [ts retain];
    }
    BOOL newOd = [[parsed objectForKey:@"opendeckConnected"] boolValue];
    NSString *newTr = [parsed objectForKey:@"transport"];
    BOOL statusDirty = (newOd != _odConnected);
    if ([newTr isKindOfClass:[NSString class]] && [newTr length] > 0 && ![newTr isEqualToString:_transportName]) {
        [_transportName release];
        _transportName = [newTr retain];
        statusDirty = YES;
    }
    if (statusDirty) {
        _odConnected = newOd;
        [self updateStatusText];
    }

    // Update bottom-bar PC Volume slider & mute button
    NSString *volStr = [_widgets objectForKey:@"volume"];
    if ([volStr isKindOfClass:[NSString class]] && [volStr length] > 0) {
        BOOL muted = [volStr isEqualToString:@"MUTE"];
        _barMuteBtn.backgroundColor = muted
            ? [UIColor colorWithRed:0.85f green:0.21f blue:0.20f alpha:1.0f]
            : [UIColor colorWithRed:0.18f green:0.21f blue:0.28f alpha:1.0f];
        [_barMuteBtn setTitle:(muted ? @"OFF" : @"SOUND") forState:UIControlStateNormal];
        if (!_isDraggingBarVol) {
            _barVolLabel.text = volStr;
            if (!muted) {
                float vp = [volStr floatValue];
                if (vp >= 0.0f && vp <= 100.0f) _barVolSlider.value = vp;
            }
        }
    }

    if (toggleChanged) {
        [self rebuildMonitoringView];
    } else {
        NSArray *pages = [_config objectForKey:@"pages"];
        if (_currentPage < (NSInteger)[pages count]) {
            NSArray *buttons = [[pages objectAtIndex:_currentPage] objectForKey:@"buttons"];
            for (NSNumber *k in _widgetLabels) {
                NSInteger idx = [k integerValue];
                if (idx < (NSInteger)[buttons count]) {
                    NSDictionary *b = [buttons objectAtIndex:idx];
                    NSString *wk = [b isKindOfClass:[NSDictionary class]] ? [b objectForKey:@"widget"] : nil;
                    NSString *swk = [b isKindOfClass:[NSDictionary class]] ? [b objectForKey:@"subWidget"] : nil;
                    NSString *gwk = [b isKindOfClass:[NSDictionary class]] ? [b objectForKey:@"graphWidget"] : nil;
                    NSString *val = wk ? [_widgets objectForKey:wk] : nil;
                    if (val) {
                        UILabel *lbl = [_widgetLabels objectForKey:k];
                        if (![lbl.text isEqualToString:val]) lbl.text = val;
                        SparklineView *sv = [_widgetGraphs objectForKey:k];
                        if (sv) {
                            NSString *gSrc = (gwk && [_widgets objectForKey:gwk]) ? [_widgets objectForKey:gwk] : val;
                            float pct = parseWidgetPercent(gSrc);
                            if (pct >= 0.0f) [sv pushValue:pct];
                        }
                    }
                    if (swk) {
                        NSString *sval = [_widgets objectForKey:swk];
                        UILabel *slbl = [_widgetSubLabels objectForKey:k];
                        if (sval && slbl && ![slbl.text isEqualToString:sval]) slbl.text = sval;
                    }
                    if (_monDetailOverlay && !_monDetailOverlay.hidden && [k integerValue] == _monDetailIdx) {
                        if (val && ![_monDetailValLbl.text isEqualToString:val]) _monDetailValLbl.text = val;
                        if (swk) {
                            NSString *sval = [_widgets objectForKey:swk];
                            if (sval && ![_monDetailSubLbl.text isEqualToString:sval]) _monDetailSubLbl.text = sval;
                        }
                        NSString *gSrc = (gwk && [_widgets objectForKey:gwk]) ? [_widgets objectForKey:gwk] : val;
                        float pct = parseWidgetPercent(gSrc);
                        if (pct >= 0.0f && _monDetailGraph) [_monDetailGraph pushValue:pct];
                    }
                }
            }
        }
    }
}

- (void)applyDecodedODImage:(UIImage *)img forPos:(NSInteger)pos {
    NSNumber *key = [NSNumber numberWithInteger:pos];
    if (img) {
        [_odImages setObject:img forKey:key];
    } else {
        [_odImages removeObjectForKey:key];
    }
    UIButton *btn = [_odButtons objectForKey:key];
    if (btn) {
        if (btn.highlighted) btn.highlighted = NO;
        btn.layer.borderWidth = 2.0f;
        [btn setImage:img forState:UIControlStateNormal];
        btn.backgroundColor = img
            ? [UIColor colorWithRed:0.043f green:0.051f blue:0.071f alpha:1.0f]
            : [UIColor colorWithRed:0.067f green:0.078f blue:0.110f alpha:1.0f];
        btn.layer.borderColor = img
            ? [UIColor colorWithRed:0.15f green:0.17f blue:0.22f alpha:1.0f].CGColor
            : [UIColor colorWithRed:0.12f green:0.14f blue:0.19f alpha:1.0f].CGColor;
        [btn setNeedsDisplay];
        if (btn.imageView) [btn.imageView setNeedsDisplay];
    }
}

// ---------------------------------------------------------------------------
// Background POSIX TCP Server (USB usbmuxd connects to 127.0.0.1:8766)
// Decodes JSON and UIImage OFF the main thread for locked 60 FPS!
// ---------------------------------------------------------------------------
static int recv_exact(int fd, void *buf, size_t n) {
    uint8_t *p = (uint8_t *)buf;
    size_t got = 0;
    while (got < n) {
        ssize_t r = recv(fd, p + got, n - got, 0);
        if (r <= 0) return -1;
        got += (size_t)r;
    }
    return 0;
}

- (void)cancelDisconnectSleepTimer {
    if (_disconnectSleepTimer) {
        [_disconnectSleepTimer invalidate];
        [_disconnectSleepTimer release];
        _disconnectSleepTimer = nil;
    }
}

- (void)scheduleDisconnectSleepTimer {
    [self cancelDisconnectSleepTimer];
    _disconnectSleepTimer = [[NSTimer scheduledTimerWithTimeInterval:10.0
                                                              target:self
                                                            selector:@selector(onDisconnectSleepTimeout)
                                                            userInfo:nil
                                                             repeats:NO] retain];
}

- (void)onDisconnectSleepTimeout {
    [self cancelDisconnectSleepTimer];
    if (!_usbConnected) {
        CFNotificationCenterPostNotification(
            CFNotificationCenterGetDarwinNotifyCenter(),
            CFSTR("com.ipad.streamdeck.sleep"),
            NULL, NULL, TRUE);
        // Quit the app cleanly before SpringBoard locks so Lock Screen NEVER overlaps!
        exit(0);
    }
}

- (void)usbServerThread {
    NSAutoreleasePool *outerPool = [[NSAutoreleasePool alloc] init];
    while (1) {
        int srv = socket(AF_INET, SOCK_STREAM, 0);
        if (srv < 0) {
            sleep(1);
            continue;
        }
        int yes = 1;
        setsockopt(srv, SOL_SOCKET, SO_REUSEADDR, &yes, sizeof(yes));
#ifdef SO_REUSEPORT
        setsockopt(srv, SOL_SOCKET, SO_REUSEPORT, &yes, sizeof(yes));
#endif

        struct sockaddr_in addr;
        memset(&addr, 0, sizeof(addr));
        addr.sin_family = AF_INET;
        addr.sin_port = htons(USB_LISTEN_PORT);
        addr.sin_addr.s_addr = htonl(INADDR_ANY);

        if (bind(srv, (struct sockaddr *)&addr, sizeof(addr)) < 0 || listen(srv, 4) < 0) {
            close(srv);
            sleep(1);
            continue;
        }

        while (1) {
            int cli = accept(srv, NULL, NULL);
            if (cli < 0) {
                usleep(200000);
                break;
            }
            int nodelay = 1;
            setsockopt(cli, IPPROTO_TCP, TCP_NODELAY, &nodelay, sizeof(nodelay));

            pthread_mutex_lock(&_sockMutex);
            if (_clientSock >= 0) close(_clientSock);
            _clientSock = cli;
            pthread_mutex_unlock(&_sockMutex);

            // Immediately advertise all cached OpenDeck icon hashes + asset keys saved on iPad's 32GB flash!
            {
                NSArray *files = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:_odDiskCacheDir error:nil];
                if ([files count] > 0) {
                    NSMutableData *hPayload = [NSMutableData dataWithCapacity:[files count] * 8];
                    for (NSString *fn in files) {
                        if ([fn length] == 20 && [fn hasSuffix:@".jpg"]) {
                            unsigned long long hv = 0;
                            NSScanner *sc = [NSScanner scannerWithString:[fn substringToIndex:16]];
                            if ([sc scanHexLongLong:&hv]) {
                                uint8_t be[8];
                                for (int k = 7; k >= 0; k--) { be[k] = (uint8_t)(hv & 0xFF); hv >>= 8; }
                                [hPayload appendBytes:be length:8];
                            }
                        }
                    }
                    if ([hPayload length] > 0) {
                        [self sendFrameType:MSG_OD_HAVE_HASHES payload:[hPayload bytes] length:(uint32_t)[hPayload length]];
                    }
                }
                NSArray *afiles = [[NSFileManager defaultManager] contentsOfDirectoryAtPath:_assetDiskCacheDir error:nil];
                if ([afiles count] > 0) {
                    NSMutableString *keysStr = [NSMutableString stringWithCapacity:[afiles count] * 24];
                    for (NSString *fn in afiles) {
                        if ([fn hasSuffix:@".img"]) {
                            NSString *k = [[fn substringToIndex:[fn length] - 4] stringByReplacingOccurrencesOfString:@"__" withString:@":"];
                            if ([keysStr length] > 0) [keysStr appendString:@"\n"];
                            [keysStr appendString:k];
                        }
                    }
                    if ([keysStr length] > 0) {
                        NSData *kd = [keysStr dataUsingEncoding:NSUTF8StringEncoding];
                        [self sendFrameType:MSG_HAVE_ASSETS payload:[kd bytes] length:(uint32_t)[kd length]];
                    }
                }
            }

            dispatch_async(dispatch_get_main_queue(), ^{
                _usbConnected = YES;
                [self cancelDisconnectSleepTimer];
                if (_clockOverlay) _clockOverlay.hidden = YES;
                if (_shutdownOverlay) _shutdownOverlay.hidden = YES;
                if (_clipBackdrop) _clipBackdrop.hidden = YES;
                if (_queueBackdrop) _queueBackdrop.hidden = YES;
                if (_activeTab != 0) {
                    _activeTab = 0;
                    [self updatePillSelectionAnimated:NO];
                }
                [self updateStatusText];
            });

            while (1) {
                uint8_t hdr[5];
                if (recv_exact(cli, hdr, 5) < 0) break;
                uint8_t mtype = hdr[0];
                uint32_t nlen = 0;
                memcpy(&nlen, hdr + 1, 4);
                uint32_t len = ntohl(nlen);
                if (len > 4 * 1024 * 1024) break;

                NSAutoreleasePool *framePool = [[NSAutoreleasePool alloc] init];
                NSMutableData *buf = [NSMutableData dataWithLength:len];
                if (len > 0 && recv_exact(cli, [buf mutableBytes], len) < 0) {
                    [framePool release];
                    break;
                }

                if (mtype == MSG_CONFIG) {
                    id parsed = [NSJSONSerialization JSONObjectWithData:buf options:0 error:nil];
                    if ([parsed isKindOfClass:[NSDictionary class]]) {
                        NSDictionary *retained = [parsed retain];
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self handleIncomingConfig:retained];
                            [retained release];
                        });
                    }
                } else if (mtype == MSG_WIDGETS) {
                    id parsed = [NSJSONSerialization JSONObjectWithData:buf options:0 error:nil];
                    if ([parsed isKindOfClass:[NSDictionary class]]) {
                        NSDictionary *retained = [parsed retain];
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self handleIncomingWidgets:retained];
                            [retained release];
                        });
                    }
                } else if (mtype == MSG_MON_DETAIL) {
                    id parsed = [NSJSONSerialization JSONObjectWithData:buf options:0 error:nil];
                    if ([parsed isKindOfClass:[NSDictionary class]]) {
                        NSDictionary *retained = [parsed retain];
                        dispatch_async(dispatch_get_main_queue(), ^{
                            NSString *m = [retained objectForKey:@"metric"];
                            NSArray *procs = [retained objectForKey:@"procs"];
                            if (_monDetailMetric && [m isKindOfClass:[NSString class]] && [m isEqualToString:_monDetailMetric]) {
                                [_monDetailProcs release];
                                _monDetailProcs = [procs isKindOfClass:[NSArray class]] ? [procs retain] : nil;
                                [self rebuildMonDetailProcsUI];
                            }
                            [retained release];
                        });
                    }
                } else if (mtype == MSG_OD_IMG && len >= 1) {
                    const uint8_t *bytes = (const uint8_t *)[buf bytes];
                    NSInteger pos = bytes[0];
                    if (len > 1) {
                        uint64_t h = fnv1a_64(bytes + 1, len - 1);
                        NSNumber *hKey = [NSNumber numberWithUnsignedLongLong:h];
                        // Check iPad-local pre-rounded UIImage cache FIRST (0ms decode on hit, 0% chance of miss!)
                        UIImage *cached = nil;
                        @synchronized(_odImgCache) {
                            cached = [[_odImgCache objectForKey:hKey] retain];
                            if (cached) {
                                [_odImgCacheOrder removeObject:hKey];
                                [_odImgCacheOrder addObject:hKey];
                            }
                        }
                        if (cached) {
                            dispatch_async(dispatch_get_main_queue(), ^{
                                [self applyDecodedODImage:cached forPos:pos];
                                [cached release];
                            });
                        } else {
                            NSData *imgData = [buf subdataWithRange:NSMakeRange(1, len - 1)];
                            // Save persistently to iPad disk cache if not already stored
                            NSString *diskPath = [_odDiskCacheDir stringByAppendingPathComponent:[NSString stringWithFormat:@"%016llx.jpg", (unsigned long long)h]];
                            if (![[NSFileManager defaultManager] fileExistsAtPath:diskPath]) {
                                [imgData writeToFile:diskPath atomically:NO];
                            }
                            UIImage *raw = [UIImage imageWithData:imgData];
                            if (raw) {
                                UIImage *rounded = [makeRoundedKeyImage(raw, _odKeySize, 16.0f) retain];
                                @synchronized(_odImgCache) {
                                    [_odImgCache setObject:rounded forKey:hKey];
                                    [_odImgCacheOrder removeObject:hKey];
                                    [_odImgCacheOrder addObject:hKey];
                                    if ([_odImgCacheOrder count] > OD_IMG_CACHE_MAX) {
                                        NSNumber *evict = [_odImgCacheOrder objectAtIndex:0];
                                        [_odImgCache removeObjectForKey:evict];
                                        [_odImgCacheOrder removeObjectAtIndex:0];
                                    }
                                }
                                dispatch_async(dispatch_get_main_queue(), ^{
                                    [self applyDecodedODImage:rounded forPos:pos];
                                    [rounded release];
                                });
                            }
                        }
                    } else {
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self applyDecodedODImage:nil forPos:pos];
                        });
                    }
                } else if (mtype == MSG_OD_BATCH && len >= 9) {
                    const uint8_t *bytes = (const uint8_t *)[buf bytes];
                    uint32_t count = len / 9;
                    NSMutableDictionary *batchMap = [[NSMutableDictionary alloc] initWithCapacity:count];
                    for (uint32_t idx = 0; idx < count; idx++) {
                        const uint8_t *entry = bytes + idx * 9;
                        NSInteger pos = entry[0];
                        uint64_t h = 0;
                        for (int k = 0; k < 8; k++) h = (h << 8) | (uint64_t)entry[1 + k];
                        NSNumber *pKey = [NSNumber numberWithInteger:pos];
                        if (h == 0) {
                            [batchMap setObject:[NSNull null] forKey:pKey];
                            continue;
                        }
                        NSNumber *hKey = [NSNumber numberWithUnsignedLongLong:h];
                        UIImage *cached = nil;
                        @synchronized(_odImgCache) {
                            cached = [[_odImgCache objectForKey:hKey] retain];
                            if (cached) {
                                [_odImgCacheOrder removeObject:hKey];
                                [_odImgCacheOrder addObject:hKey];
                            }
                        }
                        if (!cached) {
                            NSString *diskPath = [_odDiskCacheDir stringByAppendingPathComponent:[NSString stringWithFormat:@"%016llx.jpg", (unsigned long long)h]];
                            NSData *diskData = [NSData dataWithContentsOfFile:diskPath];
                            if (diskData) {
                                UIImage *raw = [UIImage imageWithData:diskData];
                                if (raw) {
                                    cached = [makeRoundedKeyImage(raw, _odKeySize, 16.0f) retain];
                                    @synchronized(_odImgCache) {
                                        [_odImgCache setObject:cached forKey:hKey];
                                        [_odImgCacheOrder removeObject:hKey];
                                        [_odImgCacheOrder addObject:hKey];
                                        if ([_odImgCacheOrder count] > OD_IMG_CACHE_MAX) {
                                            NSNumber *evict = [_odImgCacheOrder objectAtIndex:0];
                                            [_odImgCache removeObjectForKey:evict];
                                            [_odImgCacheOrder removeObjectAtIndex:0];
                                        }
                                    }
                                }
                            }
                        }
                        if (cached) {
                            [batchMap setObject:cached forKey:pKey];
                            [cached release];
                        } else {
                            [self sendFrameType:MSG_OD_NEED_IMG payload:entry length:9];
                        }
                    }
                    dispatch_async(dispatch_get_main_queue(), ^{
                        [CATransaction begin];
                        [CATransaction setDisableActions:YES];
                        for (NSNumber *pKey in batchMap) {
                            id val = [batchMap objectForKey:pKey];
                            UIImage *im = (val == [NSNull null]) ? nil : (UIImage *)val;
                            [self applyDecodedODImage:im forPos:[pKey integerValue]];
                        }
                        [CATransaction commit];
                        [batchMap release];
                    });
                } else if (mtype == MSG_OD_IMG_REF && len >= 9) {
                    const uint8_t *bytes = (const uint8_t *)[buf bytes];
                    NSInteger pos = bytes[0];
                    uint64_t h = 0;
                    for (int k = 0; k < 8; k++) h = (h << 8) | (uint64_t)bytes[1 + k];
                    NSNumber *hKey = [NSNumber numberWithUnsignedLongLong:h];
                    UIImage *cached = nil;
                    @synchronized(_odImgCache) {
                        cached = [[_odImgCache objectForKey:hKey] retain];
                        if (cached) {
                            [_odImgCacheOrder removeObject:hKey];
                            [_odImgCacheOrder addObject:hKey];
                        }
                    }
                    if (!cached) {
                        // Try persistent iPad disk cache!
                        NSString *diskPath = [_odDiskCacheDir stringByAppendingPathComponent:[NSString stringWithFormat:@"%016llx.jpg", (unsigned long long)h]];
                        NSData *diskData = [NSData dataWithContentsOfFile:diskPath];
                        if (diskData) {
                            UIImage *raw = [UIImage imageWithData:diskData];
                            if (raw) {
                                cached = [makeRoundedKeyImage(raw, _odKeySize, 16.0f) retain];
                                @synchronized(_odImgCache) {
                                    [_odImgCache setObject:cached forKey:hKey];
                                    [_odImgCacheOrder removeObject:hKey];
                                    [_odImgCacheOrder addObject:hKey];
                                    if ([_odImgCacheOrder count] > OD_IMG_CACHE_MAX) {
                                        NSNumber *evict = [_odImgCacheOrder objectAtIndex:0];
                                        [_odImgCache removeObjectForKey:evict];
                                        [_odImgCacheOrder removeObjectAtIndex:0];
                                    }
                                }
                            }
                        }
                    }
                    if (cached) {
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self applyDecodedODImage:cached forPos:pos];
                            [cached release];
                        });
                    } else {
                        // Self-heal: ask PC to send full image bytes immediately!
                        [self sendFrameType:MSG_OD_NEED_IMG payload:bytes length:9];
                    }
                } else if (mtype == MSG_ASSET_IMG && len >= 3) {
                    const uint8_t *bytes = (const uint8_t *)[buf bytes];
                    uint16_t nameLen = ((uint16_t)bytes[0] << 8) | (uint16_t)bytes[1];
                    if ((uint32_t)(2 + nameLen) < len) {
                        NSString *assetName = [[NSString alloc] initWithBytes:bytes + 2 length:nameLen encoding:NSUTF8StringEncoding];
                        NSData *imgData = [buf subdataWithRange:NSMakeRange(2 + nameLen, len - 2 - nameLen)];
                        // Persist app icons, Discord PPs, and Cider queue covers on iPad's 32GB flash!
                        if (assetName && ([assetName hasPrefix:@"appicon:"] || [assetName hasPrefix:@"dcavatar:"] || [assetName hasPrefix:@"cqart:"])) {
                            NSString *safeFn = [[assetName stringByReplacingOccurrencesOfString:@":" withString:@"__"] stringByAppendingString:@".img"];
                            NSString *apath = [_assetDiskCacheDir stringByAppendingPathComponent:safeFn];
                            if (![[NSFileManager defaultManager] fileExistsAtPath:apath]) {
                                [imgData writeToFile:apath atomically:NO];
                            }
                        }
                        UIImage *img = [[UIImage imageWithData:imgData] retain];
                        if (assetName && img) {
                            dispatch_async(dispatch_get_main_queue(), ^{
                                [_assetImages setObject:img forKey:assetName];
                                if ([assetName hasPrefix:@"appicon:"]) {
                                    [self rebuildMixerAppsUI];
                                } else if ([assetName hasPrefix:@"dcavatar:"]) {
                                    [self rebuildDiscordVoiceUI];
                                } else if ([assetName hasPrefix:@"cqart:"]) {
                                    NSArray *views = [_queueArtViews objectForKey:assetName];
                                    for (UIImageView *iv in views) {
                                        iv.image = img;
                                    }
                                }
                                [assetName release];
                                [img release];
                            });
                        } else {
                            [assetName release];
                            [img release];
                        }
                    }
                } else if (mtype == MSG_OD_CLEAR) {
                    dispatch_async(dispatch_get_main_queue(), ^{
                        [_odImages removeAllObjects];
                        if ([_odButtons count] > 0) {
                            UIColor *emptyBg = [UIColor colorWithRed:0.067f green:0.078f blue:0.110f alpha:1.0f];
                            CGColorRef emptyBd = [UIColor colorWithRed:0.12f green:0.14f blue:0.19f alpha:1.0f].CGColor;
                            for (NSNumber *k in _odButtons) {
                                UIButton *btn = [_odButtons objectForKey:k];
                                [btn setImage:nil forState:UIControlStateNormal];
                                btn.backgroundColor = emptyBg;
                                btn.layer.borderColor = emptyBd;
                            }
                        } else {
                            [self rebuildOpenDeckView];
                        }
                    });
                } else if (mtype == MSG_CONFIRM_SHUTDOWN) {
                    dispatch_async(dispatch_get_main_queue(), ^{
                        [self showShutdownConfirmOverlay];
                    });
                } else if (mtype == MSG_CIDER_QUEUE && len > 0) {
                    id parsed = [NSJSONSerialization JSONObjectWithData:buf options:0 error:nil];
                    if ([parsed isKindOfClass:[NSDictionary class]]) {
                        NSDictionary *retained = [parsed retain];
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self showCiderQueueData:retained];
                            [retained release];
                        });
                    }
                } else if (mtype == MSG_AGY_SESSIONS) {
                    id parsed = [NSJSONSerialization JSONObjectWithData:buf options:0 error:nil];
                    if ([parsed isKindOfClass:[NSDictionary class]]) {
                        NSDictionary *retained = [parsed retain];
                        dispatch_async(dispatch_get_main_queue(), ^{
                            NSArray *sess = [retained objectForKey:@"sessions"];
                            NSString *sel = [retained objectForKey:@"selected"];
                            NSString *htmlDoc = [retained objectForKey:@"html"];
                            BOOL sessChanged = !(_agySessions && [sess isKindOfClass:[NSArray class]] && [_agySessions isEqualToArray:sess]);
                            BOOL selChanged = ([sel isKindOfClass:[NSString class]] && [sel length] > 0 && !(_agySelectedId && [_agySelectedId isEqualToString:sel]));
                            if (sessChanged) {
                                [_agySessions release];
                                _agySessions = [sess isKindOfClass:[NSArray class]] ? [sess retain] : nil;
                            }
                            if ([sel isKindOfClass:[NSString class]] && [sel length] > 0) {
                                if (selChanged) {
                                    [_agySelectedId release];
                                    _agySelectedId = [sel retain];
                                }
                                for (NSDictionary *s in _agySessions) {
                                    if ([[s objectForKey:@"id"] isEqualToString:sel]) {
                                        _agyLogHdr.text = [s objectForKey:@"title"] ?: @"Live Transcript";
                                        if (_agyStopBtn) _agyStopBtn.hidden = ![[s objectForKey:@"status"] isEqualToString:@"active"];
                                        break;
                                    }
                                }
                            }
                            if ([htmlDoc isKindOfClass:[NSString class]] && [htmlDoc length] > 0 && _agyWebView) {
                                NSData *hd = [htmlDoc dataUsingEncoding:NSUTF8StringEncoding];
                                uint64_t hh = hd ? fnv1a_64((const uint8_t *)[hd bytes], (uint32_t)[hd length]) : 0;
                                if (hh != _agyLastHtmlHash) {
                                    _agyLastHtmlHash = hh;
                                    int ww = (int)_agyWebView.bounds.size.width;
                                    if (ww < 300) ww = 620;
                                    NSString *vp = [NSString stringWithFormat:@"width=%d,initial-scale=1,maximum-scale=1,user-scalable=no", ww];
                                    NSString *sized = [htmlDoc stringByReplacingOccurrencesOfString:@"width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no" withString:vp];
                                    NSString *wCss = [NSString stringWithFormat:@"<style>html,body{width:%dpx!important;max-width:%dpx!important;overflow-x:hidden!important;}</style></head>", ww, ww];
                                    sized = [sized stringByReplacingOccurrencesOfString:@"</head>" withString:wCss];
                                    [_agyWebView loadHTMLString:sized baseURL:nil];
                                }
                            }
                            if (sessChanged || selChanged || [_agySessScroll.subviews count] == 0) {
                                [self rebuildAgySessionsUI];
                            }
                            [retained release];
                        });
                    }
                } else if (mtype == MSG_SCREEN_FRAME && len > 0) {
                    if (!_scrFrameBusy) {
                        _scrFrameBusy = 1;
                        UIImage *img = [[UIImage imageWithData:buf] retain];
                        if (img) {
                            dispatch_async(dispatch_get_main_queue(), ^{
                                if (_scrPrevOverlay && !_scrPrevOverlay.hidden && _scrPrevIV) {
                                    _scrPrevIV.image = img;
                                }
                                [img release];
                                _scrFrameBusy = 0;
                            });
                        } else {
                            _scrFrameBusy = 0;
                        }
                    }
                } else if (mtype == MSG_OPEN_OVERLAY && len >= 1) {
                    uint8_t ov = ((const uint8_t *)[buf bytes])[0];
                    dispatch_async(dispatch_get_main_queue(), ^{
                        if (ov == 1) {
                            [self onOpenTerminalOverlay];
                        } else if (ov == 2) {
                            [self onToggleClipboardPanel];
                        } else if (ov == 3) {
                            [self openAgySessionsOverlay];
                        } else if (ov == 4) {
                            [self openScreenPreviewOverlay];
                        }
                    });
                } else if (mtype == MSG_TERM_OUT && len > 0) {
                    NSString *chunk = [[NSString alloc] initWithData:buf encoding:NSUTF8StringEncoding];
                    if (chunk) {
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [self appendTerminalText:chunk];
                            [chunk release];
                        });
                    }
                } else if (mtype == MSG_AUDIO_PCM && len > 0) {
                    aqPushPCM([buf bytes], len);
                } else if (mtype == MSG_ARTWORK && len > 0) {
                    UIImage *art = [[UIImage imageWithData:buf] retain];
                    if (art) {
                        dispatch_async(dispatch_get_main_queue(), ^{
                            [_npArtwork release];
                            _npArtwork = [art retain];
                            _npArtView.image = art;
                            [art release];
                        });
                    }
                }
                [framePool release];
            }

            pthread_mutex_lock(&_sockMutex);
            if (_clientSock == cli) _clientSock = -1;
            pthread_mutex_unlock(&_sockMutex);
            close(cli);

            dispatch_async(dispatch_get_main_queue(), ^{
                _usbConnected = NO;
                _odConnected = NO;
                [self updateStatusText];
                [self scheduleDisconnectSleepTimer];
            });
        }
        close(srv);
    }
    [outerPool release];
}

- (void)startUSBServer {
    [self performSelectorInBackground:@selector(usbServerThread) withObject:nil];
}

@end

// ---------------------------------------------------------------------------
// AppDelegate & iOS 5.1 LC_UNIXTHREAD Entry Point
// ---------------------------------------------------------------------------
@interface DeckAppDelegate : NSObject <UIApplicationDelegate> {
    UIWindow *_window;
    DeckViewController *_vc;
}
@end

@implementation DeckAppDelegate

- (BOOL)application:(UIApplication *)application didFinishLaunchingWithOptions:(NSDictionary *)launchOptions {
    [application setStatusBarHidden:YES];
    [application setIdleTimerDisabled:YES];

    _window = [[UIWindow alloc] initWithFrame:[[UIScreen mainScreen] bounds]];
    _vc = [[DeckViewController alloc] init];
    _window.rootViewController = _vc;
    [_window makeKeyAndVisible];
    return YES;
}

- (void)dealloc {
    [_vc release];
    [_window release];
    [super dealloc];
}

@end

int main(int argc, char *argv[]) {
    NSAutoreleasePool *pool = [[NSAutoreleasePool alloc] init];
    int ret = UIApplicationMain(argc, argv, nil, @"DeckAppDelegate");
    [pool release];
    return ret;
}

// Real iOS 5.1 ARMv7 LC_UNIXTHREAD startup (passes kernel argc/argv to main)
__attribute__((naked, used))
void start(void) {
    __asm__ volatile(
        "ldr r0, [sp]\n"
        "add r1, sp, #4\n"
        "mov r2, sp\n"
        "bic r2, r2, #7\n"
        "mov sp, r2\n"
        "bl _main\n"
        "bl _exit\n"
    );
}
