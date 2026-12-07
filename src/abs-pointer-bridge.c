// SPDX-License-Identifier: Apache-2.0
//
// abs-pointer-bridge: lets an absolute QEMU pointer drive the Android cursor.
//
// Android's EventHub classifies a device as a mouse only when it reports
// BTN_MOUSE with REL_X/REL_Y, and as a touchscreen only when it reports
// BTN_TOUCH. The QEMU USB tablet reports ABS_X/ABS_Y with mouse buttons and
// neither, so Android ignores its position. This bridge grabs the tablet and
// replays it through a uinput relative mouse. It first pins the cursor at the
// origin, then emits the deltas that move Android's cursor to the tablet's
// absolute position, tracking the cursor model with the same clamping Android
// applies at the display edges. Android can move its cursor on its own, for
// example on a user switch or a display change, so after every pause of
// RESYNC_IDLE_NS the bridge pins the cursor again before the next move.
//
// The gain argument is Android's pixels per relative count. With
// mouse_pointer_acceleration_enabled=0 it is
// calculateBaseGain(pointer_speed) * density / 320.
//
// Usage: abs-pointer-bridge WIDTH HEIGHT GAIN [DEVICE_NAME]

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/input.h>
#include <linux/uinput.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <time.h>
#include <unistd.h>

#define RESYNC_IDLE_NS 500000000LL

static long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

static int open_named(const char *want) {
    DIR *d = opendir("/dev/input");
    if (!d) return -1;
    struct dirent *e;
    while ((e = readdir(d))) {
        if (strncmp(e->d_name, "event", 5)) continue;
        char path[300];
        snprintf(path, sizeof path, "/dev/input/%s", e->d_name);
        int fd = open(path, O_RDONLY);
        if (fd < 0) continue;
        char name[256] = {0};
        ioctl(fd, EVIOCGNAME(sizeof name - 1), name);
        if (!strcmp(name, want)) { closedir(d); return fd; }
        close(fd);
    }
    closedir(d);
    return -1;
}

static void emit(int fd, int type, int code, int value) {
    struct input_event ev;
    memset(&ev, 0, sizeof ev);
    ev.type = type; ev.code = code; ev.value = value;
    if (write(fd, &ev, sizeof ev) != (ssize_t)sizeof ev) perror("uinput write");
}

int main(int argc, char **argv) {
    if (argc < 4) {
        fprintf(stderr, "usage: %s WIDTH HEIGHT GAIN [DEVICE_NAME]\n", argv[0]);
        return 2;
    }
    const double w = atof(argv[1]), h = atof(argv[2]), gain = atof(argv[3]);
    const char *name = argc > 4 ? argv[4] : "QEMU QEMU USB Tablet";
    if (w <= 1 || h <= 1 || gain <= 0) { fprintf(stderr, "bad geometry\n"); return 2; }

    int in = -1;
    for (int i = 0; i < 100 && in < 0; i++) { in = open_named(name); if (in < 0) usleep(100000); }
    if (in < 0) { fprintf(stderr, "no input device named \"%s\"\n", name); return 1; }
    struct input_absinfo ax, ay;
    if (ioctl(in, EVIOCGABS(ABS_X), &ax) || ioctl(in, EVIOCGABS(ABS_Y), &ay)) {
        perror("EVIOCGABS"); return 1;
    }
    if (ioctl(in, EVIOCGRAB, 1)) perror("EVIOCGRAB (continuing)");

    int out = open("/dev/uinput", O_WRONLY | O_NONBLOCK);
    if (out < 0) { perror("/dev/uinput"); return 1; }
    ioctl(out, UI_SET_EVBIT, EV_KEY);
    ioctl(out, UI_SET_EVBIT, EV_REL);
    ioctl(out, UI_SET_EVBIT, EV_SYN);
    const int keys[] = {BTN_LEFT, BTN_RIGHT, BTN_MIDDLE, BTN_SIDE, BTN_EXTRA};
    for (unsigned i = 0; i < sizeof keys / sizeof *keys; i++) ioctl(out, UI_SET_KEYBIT, keys[i]);
    const int rels[] = {REL_X, REL_Y, REL_WHEEL, REL_HWHEEL};
    for (unsigned i = 0; i < sizeof rels / sizeof *rels; i++) ioctl(out, UI_SET_RELBIT, rels[i]);
    struct uinput_setup us;
    memset(&us, 0, sizeof us);
    us.id.bustype = BUS_VIRTUAL; us.id.vendor = 0x1d6b; us.id.product = 0x0b28; us.id.version = 1;
    snprintf(us.name, sizeof us.name, "BOOT28 absolute pointer bridge");
    if (ioctl(out, UI_DEV_SETUP, &us) || ioctl(out, UI_DEV_CREATE)) { perror("uinput create"); return 1; }
    sleep(1);

    // Pin the cursor at the origin; Android clamps it to the display.
    emit(out, EV_REL, REL_X, -32000); emit(out, EV_REL, REL_Y, -32000); emit(out, EV_SYN, SYN_REPORT, 0);
    double mx = 0, my = 0, tx = 0, ty = 0;
    int moved = 0;
    long long last_move = 0;
    fprintf(stderr, "bridging \"%s\" %gx%g gain %g\n", name, w, h, gain);

    struct input_event ev;
    while (read(in, &ev, sizeof ev) == (ssize_t)sizeof ev) {
        if (ev.type == EV_ABS && ev.code == ABS_X) {
            tx = (double)(ev.value - ax.minimum) * (w - 1) / (ax.maximum - ax.minimum); moved = 1;
        } else if (ev.type == EV_ABS && ev.code == ABS_Y) {
            ty = (double)(ev.value - ay.minimum) * (h - 1) / (ay.maximum - ay.minimum); moved = 1;
        } else if (ev.type == EV_KEY || (ev.type == EV_REL && (ev.code == REL_WHEEL || ev.code == REL_HWHEEL))) {
            emit(out, ev.type, ev.code, ev.value);
        } else if (ev.type == EV_SYN && ev.code == SYN_REPORT) {
            if (moved) {
                long long t = now_ns();
                if (t - last_move > RESYNC_IDLE_NS) {
                    emit(out, EV_REL, REL_X, -32000); emit(out, EV_REL, REL_Y, -32000);
                    emit(out, EV_SYN, SYN_REPORT, 0);
                    mx = my = 0;
                }
                last_move = t;
                long cx = lround((tx - mx) / gain), cy = lround((ty - my) / gain);
                if (cx) { emit(out, EV_REL, REL_X, (int)cx); mx = fmin(fmax(mx + cx * gain, 0), w - 1); }
                if (cy) { emit(out, EV_REL, REL_Y, (int)cy); my = fmin(fmax(my + cy * gain, 0), h - 1); }
                moved = 0;
            }
            emit(out, EV_SYN, SYN_REPORT, 0);
        }
    }
    fprintf(stderr, "input closed: %s\n", strerror(errno));
    ioctl(out, UI_DEV_DESTROY);
    return 1;
}
