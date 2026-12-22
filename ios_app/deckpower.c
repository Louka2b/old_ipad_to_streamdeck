#include <notify.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

int main(int argc, char *argv[]) {
    if (argc < 2) {
        fprintf(stderr, "Usage: deckpower <wake|sleep>\n");
        return 1;
    }
    if (argv[1][0] == 'w') {
        notify_post("com.ipad.streamdeck.wake");
        return 0;
    } else if (argv[1][0] == 's') {
        notify_post("com.ipad.streamdeck.sleep");
        return 0;
    }
    return 1;
}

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
