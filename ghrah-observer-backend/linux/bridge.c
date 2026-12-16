// SPDX-License-Identifier: Apache-2.0
/* 只在专用命名空间中运行。标准输入是定长事件，输出按窗口编号传送事件和 JPEG。 */
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/XTest.h>
#include <X11/extensions/Xcomposite.h>
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <turbojpeg.h>
#include <unistd.h>

enum { W = 1280, H = 800 };
static bool keys[256], buttons[6];

static pid_t spawn(char **argv) {
    pid_t pid = fork();
    if (pid < 0)
        exit(1);
    if (!pid) {
        int fd = open("/dev/null", O_RDONLY);
        dup2(fd, STDIN_FILENO);
        dup2(STDERR_FILENO, STDOUT_FILENO);
        execv(argv[0], argv);
        _exit(127);
    }
    return pid;
}

static long now_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000L + ts.tv_nsec / 1000000L;
}

static void input(Display *display, int op, int a, int b) {
    if (op == 0 && a < W && b < H)
        XTestFakeMotionEvent(display, 0, a, b, 0);
    if (op == 1 && a >= 1 && a <= 5) {
        buttons[a] = b;
        XTestFakeButtonEvent(display, a, b, 0);
    }
    if (op == 2 && a >= 8 && a < 256) {
        keys[a] = b;
        XTestFakeKeyEvent(display, a, b, 0);
    }
    if (op == 3) {
        for (int i = 1; i <= 5; i++)
            if (buttons[i])
                input(display, 1, i, 0);
        for (int i = 8; i < 256; i++)
            if (keys[i])
                input(display, 2, i, 0);
    }
}

/* 实例内单调编号。XID 复用或窗口撤回后重映射都不能接收旧输入。 */
enum { LIMIT = 8, OPEN = 1, FRAME, GONE, RAISE };
typedef struct {
    Window xid;
    unsigned id, w, h;
    bool started, paused;
    unsigned char *previous;
    int x, y;
    char title[257];
} Surface;
static Surface surfaces[LIMIT];
static unsigned last_id;
static Window focused, top;
static Atom protocols, delete_window;

static int stale(Display *d, XErrorEvent *e) {
    (void)d;
    /* 查询和取帧间窗口可能已销毁。 */
    if (e->error_code != BadWindow && e->error_code != BadDrawable && e->error_code != BadPixmap &&
        e->error_code != BadMatch)
        fprintf(stderr, "X11 error %d (%d)\n", e->error_code, e->request_code);
    return 0;
}

static void publish(Surface *s, int kind, const void *data, size_t size) {
    uint32_t length = htonl(size);
    uint16_t fields[] = {htons(s->id), htons(s->w), htons(s->h), htons(kind)};
    if (!fwrite(&length, 4, 1, stdout) || !fwrite(fields, sizeof(fields), 1, stdout) ||
        (size && !fwrite(data, size, 1, stdout)) || fflush(stdout))
        exit(4);
}

static void withdraw(Display *d, Window xid) {
    for (Surface *s = surfaces; s < surfaces + LIMIT; ++s)
        if (s->xid == xid) {
            if (focused == xid) {
                input(d, 3, 0, 0);
                focused = None;
            }
            publish(s, GONE, NULL, 0);
            free(s->previous);
            *s = (Surface){0};
        }
}

static void discover(Display *d) {
    XEvent e;
    while (XPending(d)) {
        XNextEvent(d, &e);
        if (e.type == UnmapNotify)
            withdraw(d, e.xunmap.window);
        if (e.type == DestroyNotify)
            withdraw(d, e.xdestroywindow.window);
    }
    Window root = DefaultRootWindow(d), r, p, *list = NULL, above = None;
    unsigned n;
    if (!XQueryTree(d, root, &r, &p, &list, &n))
        return;
    for (unsigned i = 0; i < n; i++) {
        XWindowAttributes a;
        Window win = list[i];
        if (!XGetWindowAttributes(d, win, &a) || a.map_state != IsViewable || a.override_redirect ||
            a.class != InputOutput || a.width < 32 || a.height < 32)
            continue;
        Surface *s = NULL;
        for (int k = 0; k < LIMIT; k++) {
            if (surfaces[k].xid == win) {
                s = &surfaces[k];
                break;
            }
            if (!surfaces[k].xid)
                s = &surfaces[k];
        }
        if (!s)
            exit(5);
        /* 虚拟显示只提供坐标空间。每个窗口的独立后备图像由 Composite 保存。 */
        int w = a.width > W ? W : a.width, h = a.height > H ? H : a.height;
        if (a.x || a.y || a.width != w || a.height != h)
            XMoveResizeWindow(d, win, 0, 0, w, h);
        if (!s->xid) {
            if (last_id == UINT16_MAX)
                exit(5);
            *s = (Surface){.xid = win, .id = ++last_id, .x = w / 2, .y = h / 2};
        }
        bool resized = s->w != (unsigned)w || s->h != (unsigned)h;
        if (resized) {
            free(s->previous);
            s->previous = calloc(w * h, 4);
            if (!s->previous)
                exit(3);
            s->w = w;
            s->h = h;
            s->started = false;
        }
        char *name = NULL;
        XFetchName(d, win, &name);
        if (resized || strncmp(s->title, name ? name : "", 256)) {
            snprintf(s->title, sizeof(s->title), "%s", name ? name : "");
            publish(s, OPEN, s->title, strlen(s->title));
        }
        if (name)
            XFree(name);
        above = win;
    }
    if (above && top != above) {
        for (int i = 0; i < LIMIT; i++)
            if (surfaces[i].xid == above)
                publish(&surfaces[i], RAISE, NULL, 0);
    }
    top = above;
    if (list)
        XFree(list);
}

static void route(Display *d, unsigned id, int op, int a, int b) {
    Surface *s = NULL;
    for (int i = 0; i < LIMIT; i++)
        if (surfaces[i].id == id && id)
            s = &surfaces[i];
    if (!s)
        return;
    if (op == 5) {
        XEvent e = {0};
        e.xclient = (XClientMessageEvent){.type = ClientMessage,
                                          .window = s->xid,
                                          .message_type = protocols,
                                          .format = 32,
                                          .data.l = {delete_window, CurrentTime}};
        XSendEvent(d, s->xid, False, NoEventMask, &e);
        return;
    }
    if (op == 4)
        s->paused = b;
    if (op == 3 || op == 4) {
        if (focused == s->xid && (op == 3 || b))
            input(d, 3, 0, 0);
        return;
    }
    if (s->paused)
        return;
    if ((op == 1 || op == 2) && !b && focused != s->xid)
        return;
    if (op == 0) {
        if (a >= (int)s->w || b >= (int)s->h)
            return;
        s->x = a;
        s->y = b;
    }
    if (focused != s->xid || top != s->xid) {
        if (focused != s->xid)
            input(d, 3, 0, 0);
        XRaiseWindow(d, s->xid);
        XSetInputFocus(d, s->xid, RevertToPointerRoot, CurrentTime);
        focused = top = s->xid;
        if (op != 0)
            input(d, 0, s->x, s->y);
    }
    input(d, op, a, b);
}

static void capture(Display *d, tjhandle enc, Surface *s) {
    if (!s->xid || s->paused)
        return;
    Pixmap pixels = XCompositeNameWindowPixmap(d, s->xid);
    XImage *im = XGetImage(d, pixels, 0, 0, s->w, s->h, AllPlanes, ZPixmap);
    XFreePixmap(d, pixels);
    if (!im)
        return;
    if (im->bits_per_pixel != 32 || im->bytes_per_line != (int)s->w * 4)
        exit(2);
    size_t size = s->w * s->h * 4;
    if (!s->started) {
        for (size_t i = 4; i < size; i += 4 * 13) {
            if (memcmp(im->data, im->data + i, 3)) {
                s->started = true;
                break;
            }
        }
    }
    if (s->started && memcmp(s->previous, im->data, size)) {
        memcpy(s->previous, im->data, size);
        unsigned char *jpeg = NULL;
        unsigned long length = 0;
        if (tjCompress2(enc, s->previous, s->w, s->w * 4, s->h, TJPF_BGRX, &jpeg, &length,
                        TJSAMP_444, 88, TJFLAG_FASTDCT))
            exit(3);
        publish(s, FRAME, jpeg, length);
        tjFree(jpeg);
    }
    XDestroyImage(im);
}

int main(int argc, char **argv) {
    if (argc < 2)
        return 1;
    if (!getenv("DISPLAY") || strcmp(getenv("DISPLAY"), ":91") || access("/opt/Xvfb", X_OK))
        return 1;
    char *server[] = {"/opt/Xvfb", ":91",      "-screen",    "0",       "1280x800x24", "-nolisten",
                      "tcp",       "-noreset", "-extension", "MIT-SHM", NULL};
    pid_t xvfb = spawn(server);
    Display *d = NULL;
    for (int i = 0; !d && i < 100; i++) {
        usleep(50000);
        if (waitpid(xvfb, NULL, WNOHANG))
            return 2;
        d = XOpenDisplay(":91");
    }
    if (!d)
        return 2;
    int major = 0, minor = 0;
    if (!XCompositeQueryVersion(d, &major, &minor) || (!major && minor < 2))
        return 3;
    XSetErrorHandler(stale);
    XSelectInput(d, DefaultRootWindow(d), SubstructureNotifyMask);
    XCompositeRedirectSubwindows(d, DefaultRootWindow(d), CompositeRedirectAutomatic);
    protocols = XInternAtom(d, "WM_PROTOCOLS", False);
    delete_window = XInternAtom(d, "WM_DELETE_WINDOW", False);
    pid_t app = spawn(argv + 1);
    tjhandle encoder = tjInitCompress();
    if (!encoder)
        return 3;
    long next = 0, fast = now_ms() + 6000;
    struct pollfd fd = {.fd = 0, .events = POLLIN};
    unsigned char event[7];
    size_t received = 0;
    int status = 0;
    while (!waitpid(app, &status, WNOHANG)) {
        long t = now_ms();
        if (t >= next) {
            discover(d);
            for (int i = 0; i < LIMIT; i++)
                capture(d, encoder, &surfaces[i]);
            next = t + (t < fast ? 50 : 200);
        }
        int ret = poll(&fd, 1, next > t ? next - t : 0);
        if (ret < 0 && errno == EINTR)
            continue;
        if (ret < 0 || fd.revents & (POLLHUP | POLLERR))
            break;
        if (ret && fd.revents & POLLIN) {
            ssize_t count = read(0, event + received, sizeof(event) - received);
            if (count <= 0)
                break;
            received += count;
            if (received == sizeof(event)) {
                if (XPending(d))
                    discover(d);
                route(d, event[0] * 256 + event[1], event[2], event[3] * 256 + event[4],
                      event[5] * 256 + event[6]);
                XFlush(d);
                received = 0;
                fast = now_ms() + 1500;
                if (next > fast - 1450)
                    next = fast - 1450;
            }
        }
    }
    tjDestroy(encoder);
    XCloseDisplay(d);
    for (int i = 0; i < LIMIT; i++)
        free(surfaces[i].previous);
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
}
