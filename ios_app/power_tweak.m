/*
 * iPadDeckPower.dylib — MobileSubstrate SpringBoard tweak for iOS 5.1.1
 * Listens for Darwin notifications:
 *   - com.ipad.streamdeck.sleep -> locks & turns off iPad screen
 *   - com.ipad.streamdeck.wake  -> wakes screen, unlocks, and launches StreamDeck
 */

#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <stdlib.h>

typedef void (*GSEventVoidFn)(void);

static void callGSEventFn(const char *sym) {
    GSEventVoidFn fn = (GSEventVoidFn)dlsym(RTLD_DEFAULT, sym);
    if (!fn) {
        void *h = dlopen("/System/Library/PrivateFrameworks/GraphicsServices.framework/GraphicsServices", RTLD_LAZY);
        if (h) fn = (GSEventVoidFn)dlsym(h, sym);
    }
    if (fn) fn();
}

static BOOL isAwayLocked(void) {
    Class awayCls = objc_getClass("SBAwayController");
    if (!awayCls) return NO;
    id away = objc_msgSend(awayCls, NSSelectorFromString(@"sharedAwayController"));
    if (!away) return NO;
    SEL selIsLocked = NSSelectorFromString(@"isLocked");
    if ([away respondsToSelector:selIsLocked]) {
        return ((BOOL (*)(id, SEL))objc_msgSend)(away, selIsLocked);
    }
    return NO;
}

static BOOL isStreamDeckRunning(void) {
    Class appCtrlCls = objc_getClass("SBApplicationController");
    if (!appCtrlCls) return NO;
    id appCtrl = objc_msgSend(appCtrlCls, NSSelectorFromString(@"sharedInstance"));
    if (!appCtrl) return NO;
    SEL selGetApp = NSSelectorFromString(@"applicationWithDisplayIdentifier:");
    if (![appCtrl respondsToSelector:selGetApp]) return NO;
    id sbApp = objc_msgSend(appCtrl, selGetApp, @"com.ipad.streamdeck.native");
    if (!sbApp) return NO;
    SEL selRunning = NSSelectorFromString(@"isRunning");
    if ([sbApp respondsToSelector:selRunning]) {
        return ((BOOL (*)(id, SEL))objc_msgSend)(sbApp, selRunning);
    }
    return NO;
}

static void onSleepNotification(CFNotificationCenterRef center, void *observer,
                                CFStringRef name, const void *object, CFDictionaryRef userInfo) {
    // 1. Quit iPadStreamDeck cleanly first so it NEVER collides with the Lock Screen!
    dispatch_async(dispatch_get_global_queue(DISPATCH_QUEUE_PRIORITY_DEFAULT, 0), ^{
        system("/usr/bin/killall -TERM iPadStreamDeck 2>/dev/null || /bin/killall -TERM iPadStreamDeck 2>/dev/null");
        // 2. Wait for SpringBoard to settle on Home Screen, then trigger REAL hardware sleep (GSEventLockDevice)
        // NEVER call [SBAwayController dimScreen:YES] directly — that causes the iOS 5.1.1 black screen + padlock bug!
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.45 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            if (isAwayLocked()) return;
            GSEventVoidFn fnLock = (GSEventVoidFn)dlsym(RTLD_DEFAULT, "GSEventLockDevice");
            if (!fnLock) {
                void *h = dlopen("/System/Library/PrivateFrameworks/GraphicsServices.framework/GraphicsServices", RTLD_LAZY);
                if (h) fnLock = (GSEventVoidFn)dlsym(h, "GSEventLockDevice");
            }
            if (fnLock) {
                fnLock();
            } else {
                // Fallback: simulate real physical lock button press on SpringBoard
                id app = [UIApplication sharedApplication];
                SEL selDown = NSSelectorFromString(@"lockButtonDown:");
                SEL selUp = NSSelectorFromString(@"lockButtonUp:");
                if ([app respondsToSelector:selDown] && [app respondsToSelector:selUp]) {
                    objc_msgSend(app, selDown, NULL);
                    objc_msgSend(app, selUp, NULL);
                }
            }
        });
    });
}

static void launchStreamDeckApp(void) {
    // NEVER launch on top of a locked screen (prevents Lock Screen freeze!)
    if (isAwayLocked()) return;
    // Do not force-relaunch if already running
    if (isStreamDeckRunning()) return;

    NSString *bid = @"com.ipad.streamdeck.native";

    // Method 1: Native iOS 5.1.1 SBApplicationController + SBUIController
    Class appCtrlCls = objc_getClass("SBApplicationController");
    Class uiCtrlCls = objc_getClass("SBUIController");
    if (appCtrlCls && uiCtrlCls) {
        id appCtrl = objc_msgSend(appCtrlCls, NSSelectorFromString(@"sharedInstance"));
        id uiCtrl = objc_msgSend(uiCtrlCls, NSSelectorFromString(@"sharedInstance"));
        if (appCtrl && uiCtrl) {
            SEL selGetApp = NSSelectorFromString(@"applicationWithDisplayIdentifier:");
            if ([appCtrl respondsToSelector:selGetApp]) {
                id sbApp = objc_msgSend(appCtrl, selGetApp, bid);
                if (sbApp) {
                    SEL selAct = NSSelectorFromString(@"activateApplicationAnimated:");
                    if ([uiCtrl respondsToSelector:selAct]) {
                        objc_msgSend(uiCtrl, selAct, sbApp);
                        return;
                    }
                    SEL selAct2 = NSSelectorFromString(@"activateApplicationFromSwitcher:");
                    if ([uiCtrl respondsToSelector:selAct2]) {
                        objc_msgSend(uiCtrl, selAct2, sbApp);
                        return;
                    }
                }
            }
        }
    }

    // Method 2: UIApplication fallback
    id app = [UIApplication sharedApplication];
    SEL selLaunch = NSSelectorFromString(@"launchApplicationWithIdentifier:suspended:");
    if ([app respondsToSelector:selLaunch]) {
        objc_msgSend(app, selLaunch, bid, (BOOL)NO);
    }
}

static void onWakeNotification(CFNotificationCenterRef center, void *observer,
                               CFStringRef name, const void *object, CFDictionaryRef userInfo) {
    dispatch_async(dispatch_get_main_queue(), ^{
        callGSEventFn("GSEventResetIdleTimer");
        Class awayCls = objc_getClass("SBAwayController");
        if (awayCls) {
            id away = objc_msgSend(awayCls, NSSelectorFromString(@"sharedAwayController"));
            if (away) {
                SEL selCancel = NSSelectorFromString(@"cancelDimTimer");
                if ([away respondsToSelector:selCancel]) {
                    objc_msgSend(away, selCancel);
                }
                SEL selUndim = NSSelectorFromString(@"undimScreen");
                if ([away respondsToSelector:selUndim]) {
                    objc_msgSend(away, selUndim);
                }
                if (isAwayLocked()) {
                    SEL selUnlock1 = NSSelectorFromString(@"unlockWithSound:");
                    if ([away respondsToSelector:selUnlock1]) {
                        objc_msgSend(away, selUnlock1, (BOOL)NO);
                    }
                }
            }
        }
        // Wait for unlock animation to finish, verify unlocked, then launch only if not running
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.1 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            if (isAwayLocked()) {
                Class awayCls2 = objc_getClass("SBAwayController");
                if (awayCls2) {
                    id away2 = objc_msgSend(awayCls2, NSSelectorFromString(@"sharedAwayController"));
                    SEL selUnlock2 = NSSelectorFromString(@"unlockWithSound:");
                    if (away2 && [away2 respondsToSelector:selUnlock2]) {
                        objc_msgSend(away2, selUnlock2, (BOOL)NO);
                    }
                }
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.8 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
                    launchStreamDeckApp();
                });
            } else {
                launchStreamDeckApp();
            }
        });
    });
}

__attribute__((constructor))
static void iPadDeckPowerInit(void) {
    CFNotificationCenterRef darwin = CFNotificationCenterGetDarwinNotifyCenter();
    CFNotificationCenterAddObserver(darwin, NULL, onSleepNotification,
                                    CFSTR("com.ipad.streamdeck.sleep"), NULL,
                                    CFNotificationSuspensionBehaviorDeliverImmediately);
    CFNotificationCenterAddObserver(darwin, NULL, onWakeNotification,
                                    CFSTR("com.ipad.streamdeck.wake"), NULL,
                                    CFNotificationSuspensionBehaviorDeliverImmediately);
}
