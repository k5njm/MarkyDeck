/*
 * markydeck-initrd-pinpad.c
 *
 * Minimal zero-dependency Linux framebuffer + evdev touchscreen/controller/keyboard
 * Android-style 3x4 PIN pad agent for `systemd-ask-password` (LUKS2 + TPM2-with-PIN).
 *
 * - Automatically rotates portrait-native Steam Deck panels (800x1280) 90 deg CW
 *   into landscape (1280x800) and maps touchscreen ABS coordinates accordingly.
 * - Watches /run/systemd/ask-password/ask.* for cryptsetup / TPM2 PIN prompts.
 * - Supports multitouch (FTS3528 / hid-multitouch), D-pad + A/B, and USB keyboard.
 * - `--demo <out.ppm>` renders a frame to a PPM image for headless CI verification.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/input.h>
#include <linux/kd.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#define MAX_PIN 64
#define MAX_EVDEVS 16
#define ASK_DIR "/run/systemd/ask-password"

/* Tokyo Night palette (0x00RRGGBB) */
#define COL_BG          0x1a1b26u
#define COL_SURFACE     0x24283bu
#define COL_SURFACE_HI  0x3b4261u
#define COL_ACCENT      0x7aa2f7u
#define COL_GREEN       0x9ece6au
#define COL_RED         0xf7768eu
#define COL_TEXT        0xc0caf5u
#define COL_MUTED       0x565f89u

static volatile sig_atomic_t g_stop = 0;
static void on_sig(int sig) { (void)sig; g_stop = 1; }

/* 5x7 bitmap font for digits, uppercase ASCII, and icons (< = backspace, > = ok) */
typedef struct { char ch; uint8_t rows[7]; } Glyph;
static const Glyph FONT[] = {
    {'0', {0x0E,0x11,0x13,0x15,0x19,0x11,0x0E}},
    {'1', {0x04,0x0C,0x04,0x04,0x04,0x04,0x0E}},
    {'2', {0x0E,0x11,0x01,0x02,0x04,0x08,0x1F}},
    {'3', {0x1F,0x02,0x04,0x02,0x01,0x11,0x0E}},
    {'4', {0x02,0x06,0x0A,0x12,0x1F,0x02,0x02}},
    {'5', {0x1F,0x10,0x1E,0x01,0x01,0x11,0x0E}},
    {'6', {0x06,0x08,0x10,0x1E,0x11,0x11,0x0E}},
    {'7', {0x1F,0x01,0x02,0x04,0x08,0x08,0x08}},
    {'8', {0x0E,0x11,0x11,0x0E,0x11,0x11,0x0E}},
    {'9', {0x0E,0x11,0x11,0x0F,0x01,0x02,0x0C}},
    {'<', {0x02,0x04,0x08,0x1F,0x08,0x04,0x02}}, /* backspace arrow */
    {'>', {0x00,0x01,0x02,0x14,0x08,0x00,0x00}}, /* checkmark */
    {'A', {0x0E,0x11,0x11,0x1F,0x11,0x11,0x11}},
    {'B', {0x1E,0x11,0x11,0x1E,0x11,0x11,0x1E}},
    {'C', {0x0E,0x11,0x10,0x10,0x10,0x11,0x0E}},
    {'D', {0x1C,0x12,0x11,0x11,0x11,0x12,0x1C}},
    {'E', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x1F}},
    {'F', {0x1F,0x10,0x10,0x1E,0x10,0x10,0x10}},
    {'G', {0x0E,0x11,0x10,0x17,0x11,0x11,0x0F}},
    {'H', {0x11,0x11,0x11,0x1F,0x11,0x11,0x11}},
    {'I', {0x0E,0x04,0x04,0x04,0x04,0x04,0x0E}},
    {'K', {0x11,0x12,0x14,0x18,0x14,0x12,0x11}},
    {'L', {0x10,0x10,0x10,0x10,0x10,0x10,0x1F}},
    {'M', {0x11,0x1B,0x15,0x15,0x11,0x11,0x11}},
    {'N', {0x11,0x19,0x15,0x13,0x11,0x11,0x11}},
    {'O', {0x0E,0x11,0x11,0x11,0x11,0x11,0x0E}},
    {'P', {0x1E,0x11,0x11,0x1E,0x10,0x10,0x10}},
    {'R', {0x1E,0x11,0x11,0x1E,0x14,0x12,0x11}},
    {'S', {0x0F,0x10,0x10,0x0E,0x01,0x01,0x1E}},
    {'T', {0x1F,0x04,0x04,0x04,0x04,0x04,0x04}},
    {'U', {0x11,0x11,0x11,0x11,0x11,0x11,0x0E}},
    {'V', {0x11,0x11,0x11,0x11,0x11,0x0A,0x04}},
    {'W', {0x11,0x11,0x11,0x15,0x15,0x1B,0x11}},
    {'Y', {0x11,0x11,0x0A,0x04,0x04,0x04,0x04}},
    {'-', {0x00,0x00,0x00,0x1F,0x00,0x00,0x00}},
    {' ', {0x00,0x00,0x00,0x00,0x00,0x00,0x00}},
};

typedef struct {
    uint32_t *buf;
    int w, h;          /* logical landscape dimensions */
    int raw_w, raw_h;  /* physical fb dimensions */
    int stride_px;
    bool rotated;      /* true when portrait panel (raw_w < raw_h) rotated 90 CW */
    int fb_fd;
    uint32_t *fb_mem;
    size_t fb_size;
} Canvas;

static inline void put_px(Canvas *c, int x, int y, uint32_t col) {
    if (x < 0 || y < 0 || x >= c->w || y >= c->h) return;
    c->buf[y * c->w + x] = col;
}

static void fill_rect(Canvas *c, int x, int y, int w, int h, uint32_t col) {
    for (int j = y; j < y + h; j++)
        for (int i = x; i < x + w; i++)
            put_px(c, i, j, col);
}

static void stroke_rect(Canvas *c, int x, int y, int w, int h, int t, uint32_t col) {
    fill_rect(c, x, y, w, t, col);
    fill_rect(c, x, y + h - t, w, t, col);
    fill_rect(c, x, y, t, h, col);
    fill_rect(c, x + w - t, y, t, h, col);
}

static void fill_circle(Canvas *c, int cx, int cy, int r, uint32_t col) {
    int r2 = r * r;
    for (int dy = -r; dy <= r; dy++)
        for (int dx = -r; dx <= r; dx++)
            if (dx * dx + dy * dy <= r2)
                put_px(c, cx + dx, cy + dy, col);
}

static void draw_glyph(Canvas *c, int x, int y, char ch, int scale, uint32_t col) {
    if (ch >= 'a' && ch <= 'z') ch = (char)(ch - 'a' + 'A');
    for (size_t i = 0; i < sizeof(FONT) / sizeof(FONT[0]); i++) {
        if (FONT[i].ch == ch) {
            for (int r = 0; r < 7; r++)
                for (int col_i = 0; col_i < 5; col_i++)
                    if (FONT[i].rows[r] & (1u << (4 - col_i)))
                        fill_rect(c, x + col_i * scale, y + r * scale, scale, scale, col);
            return;
        }
    }
}

static void draw_text_centered(Canvas *c, int cx, int cy, const char *s, int scale, uint32_t col) {
    int len = (int)strlen(s);
    int total_w = len * 6 * scale - scale;
    int x = cx - total_w / 2;
    int y = cy - (7 * scale) / 2;
    for (int i = 0; i < len; i++) {
        draw_glyph(c, x + i * 6 * scale, y, s[i], scale, col);
    }
}

static void fb_flush(Canvas *c) {
    if (!c->fb_mem) return;
    if (!c->rotated) {
        for (int y = 0; y < c->h; y++)
            memcpy(&c->fb_mem[y * c->stride_px], &c->buf[y * c->w], (size_t)c->w * 4);
    } else {
        /* Portrait panel (raw_w=800, raw_h=1280) rotated 90 deg CW -> landscape (1280x800):
         * logical (lx, ly) maps to physical (px = raw_w - 1 - ly, py = lx). */
        for (int ly = 0; ly < c->h; ly++) {
            int px = c->raw_w - 1 - ly;
            if (px < 0 || px >= c->raw_w) continue;
            for (int lx = 0; lx < c->w; lx++) {
                int py = lx;
                if (py >= c->raw_h) continue;
                c->fb_mem[py * c->stride_px + px] = c->buf[ly * c->w + lx];
            }
        }
    }
}

/* 3x4 Android-style PIN pad layout */
static const char KEYS[12] = { '1','2','3','4','5','6','7','8','9','<','0','>' };

typedef struct {
    int x, y, w, h;
} Rect;

static void compute_key_rects(int cw, int ch, Rect out[12]) {
    int kw = (cw * 15) / 100;   /* ~192px on 1280 */
    int kh = (ch * 13) / 100;   /* ~104px on 800 */
    int gap_x = (cw * 2) / 100;
    int gap_y = (ch * 2) / 100;
    int grid_w = 3 * kw + 2 * gap_x;
    int start_x = (cw - grid_w) / 2;
    int start_y = (ch * 28) / 100;
    for (int r = 0; r < 4; r++) {
        for (int col = 0; col < 3; col++) {
            int idx = r * 3 + col;
            out[idx].x = start_x + col * (kw + gap_x);
            out[idx].y = start_y + r * (kh + gap_y);
            out[idx].w = kw;
            out[idx].h = kh;
        }
    }
}

static void render_ui(Canvas *c, const char *subtitle, int pin_len, int sel_idx, int active_idx) {
    fill_rect(c, 0, 0, c->w, c->h, COL_BG);
    draw_text_centered(c, c->w / 2, (c->h * 8) / 100, "MARKYDECK UNLOCK", 4, COL_TEXT);
    draw_text_centered(c, c->w / 2, (c->h * 14) / 100,
                       (subtitle && subtitle[0]) ? subtitle : "ENTER PIN", 2, COL_MUTED);

    /* PIN dot bar */
    int dots = pin_len > 12 ? 12 : pin_len;
    int slots = dots > 6 ? dots : 6;
    int spacing = 36;
    int start_cx = c->w / 2 - ((slots - 1) * spacing) / 2;
    int dot_y = (c->h * 21) / 100;
    for (int i = 0; i < slots; i++) {
        uint32_t col = (i < dots) ? COL_ACCENT : COL_SURFACE_HI;
        fill_circle(c, start_cx + i * spacing, dot_y, (i < dots) ? 10 : 7, col);
    }

    Rect rects[12];
    compute_key_rects(c->w, c->h, rects);
    for (int i = 0; i < 12; i++) {
        uint32_t bg = (i == active_idx) ? COL_ACCENT : COL_SURFACE;
        uint32_t fg = (i == active_idx) ? COL_BG : COL_TEXT;
        if (KEYS[i] == '>' && i != active_idx) fg = COL_GREEN;
        if (KEYS[i] == '<' && i != active_idx) fg = COL_RED;
        fill_rect(c, rects[i].x, rects[i].y, rects[i].w, rects[i].h, bg);
        if (i == sel_idx) {
            stroke_rect(c, rects[i].x, rects[i].y, rects[i].w, rects[i].h, 4, COL_ACCENT);
        }
        char label[2] = { KEYS[i], '\0' };
        draw_text_centered(c, rects[i].x + rects[i].w / 2, rects[i].y + rects[i].h / 2, label, 6, fg);
    }
    fb_flush(c);
}

static bool find_ask_prompt(char *sock_out, size_t sock_sz, char *msg_out, size_t msg_sz) {
    DIR *d = opendir(ASK_DIR);
    if (!d) return false;
    struct dirent *ent;
    bool found = false;
    while ((ent = readdir(d)) != NULL) {
        if (strncmp(ent->d_name, "ask.", 4) != 0) continue;
        char path[512];
        snprintf(path, sizeof(path), "%s/%s", ASK_DIR, ent->d_name);
        FILE *f = fopen(path, "r");
        if (!f) continue;
        char line[512];
        sock_out[0] = '\0';
        msg_out[0] = '\0';
        while (fgets(line, sizeof(line), f)) {
            line[strcspn(line, "\r\n")] = '\0';
            if (strncmp(line, "Socket=", 7) == 0)
                snprintf(sock_out, sock_sz, "%.*s", (int)(sock_sz - 1), line + 7);
            else if (strncmp(line, "Message=", 8) == 0)
                snprintf(msg_out, msg_sz, "%.*s", (int)(msg_sz - 1), line + 8);
        }
        fclose(f);
        if (sock_out[0]) { found = true; break; }
    }
    closedir(d);
    return found;
}

static bool reply_ask_password(const char *sock_path, const char *pin) {
    int fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return false;
    struct sockaddr_un sa;
    memset(&sa, 0, sizeof(sa));
    sa.sun_family = AF_UNIX;
    snprintf(sa.sun_path, sizeof(sa.sun_path), "%s", sock_path);
    char payload[MAX_PIN + 2];
    payload[0] = '+';
    snprintf(payload + 1, sizeof(payload) - 1, "%s", pin);
    ssize_t n = sendto(fd, payload, strlen(payload) + 1, 0, (struct sockaddr *)&sa, sizeof(sa));
    close(fd);
    return n > 0;
}

typedef struct {
    int fd;
    bool is_touch;
    int min_x, max_x, min_y, max_y;
    int cur_x, cur_y;
    bool touching;
} EvDev;

static int open_evdevs(EvDev devs[MAX_EVDEVS]) {
    DIR *d = opendir("/dev/input");
    if (!d) return 0;
    int count = 0;
    struct dirent *ent;
    while ((ent = readdir(d)) != NULL && count < MAX_EVDEVS) {
        if (strncmp(ent->d_name, "event", 5) != 0) continue;
        char path[300];
        snprintf(path, sizeof(path), "/dev/input/%s", ent->d_name);
        int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) continue;
        EvDev *ev = &devs[count];
        memset(ev, 0, sizeof(*ev));
        ev->fd = fd;
        struct input_absinfo ax, ay;
        if (ioctl(fd, EVIOCGABS(ABS_MT_POSITION_X), &ax) == 0 &&
            ioctl(fd, EVIOCGABS(ABS_MT_POSITION_Y), &ay) == 0 &&
            ax.maximum > ax.minimum && ay.maximum > ay.minimum) {
            ev->is_touch = true;
            ev->min_x = ax.minimum; ev->max_x = ax.maximum;
            ev->min_y = ay.minimum; ev->max_y = ay.maximum;
        }
        count++;
    }
    closedir(d);
    return count;
}

static int hit_test(int cw, int ch, int lx, int ly) {
    Rect rects[12];
    compute_key_rects(cw, ch, rects);
    for (int i = 0; i < 12; i++) {
        if (lx >= rects[i].x && lx < rects[i].x + rects[i].w &&
            ly >= rects[i].y && ly < rects[i].y + rects[i].h)
            return i;
    }
    return -1;
}

static int write_demo_ppm(const char *path) {
    Canvas c;
    memset(&c, 0, sizeof(c));
    c.w = 1280; c.h = 800; c.raw_w = 1280; c.raw_h = 800;
    c.buf = calloc((size_t)(c.w * c.h), sizeof(uint32_t));
    if (!c.buf) return 1;
    render_ui(&c, "ENTER TPM2 PIN", 4, 4, -1);
    FILE *f = fopen(path, "wb");
    if (!f) { free(c.buf); return 1; }
    fprintf(f, "P6\n%d %d\n255\n", c.w, c.h);
    for (int i = 0; i < c.w * c.h; i++) {
        uint32_t p = c.buf[i];
        uint8_t rgb[3] = { (uint8_t)((p >> 16) & 0xFF), (uint8_t)((p >> 8) & 0xFF), (uint8_t)(p & 0xFF) };
        fwrite(rgb, 1, 3, f);
    }
    fclose(f);
    free(c.buf);
    return 0;
}

int main(int argc, char **argv) {
    if (argc == 3 && strcmp(argv[1], "--demo") == 0) {
        return write_demo_ppm(argv[2]);
    }

    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);

    char sock_path[256] = {0}, msg[256] = {0};
    /* Wait for a systemd-ask-password prompt to appear */
    while (!g_stop && !find_ask_prompt(sock_path, sizeof(sock_path), msg, sizeof(msg))) {
        usleep(150000);
    }
    if (g_stop) return 0;

    /* Wait for the real DRM framebuffer (e.g. amdgpudrmfb) instead of the
     * transient simpledrmdrmfb stub that gets torn down milliseconds later. */
    int fb_fd = -1;
    struct fb_var_screeninfo vinfo;
    struct fb_fix_screeninfo finfo;
    memset(&vinfo, 0, sizeof(vinfo));
    memset(&finfo, 0, sizeof(finfo));
    for (int tries = 0; tries < 40 && !g_stop; tries++) {
        int fd = open("/dev/fb0", O_RDWR | O_CLOEXEC);
        if (fd >= 0) {
            if (ioctl(fd, FBIOGET_FSCREENINFO, &finfo) == 0 &&
                ioctl(fd, FBIOGET_VSCREENINFO, &vinfo) == 0 &&
                vinfo.bits_per_pixel == 32) {
                /* Wait up to ~3s (24 tries) for simpledrm to hand off to amdgpu */
                if (strstr(finfo.id, "simple") != NULL && tries < 24) {
                    close(fd);
                    usleep(125000);
                    continue;
                }
                fb_fd = fd;
                break;
            }
            close(fd);
        }
        usleep(125000);
    }
    if (fb_fd < 0) {
        fprintf(stderr, "markydeck-pinpad: /dev/fb0 unavailable\n");
        return 0;
    }

    /* Put tty1 in KD_GRAPHICS mode so fbcon does not paint over our PIN pad */
    int tty_fd = open("/dev/tty1", O_RDWR | O_CLOEXEC);
    if (tty_fd >= 0) ioctl(tty_fd, KDSETMODE, KD_GRAPHICS);

    Canvas c;
    memset(&c, 0, sizeof(c));
    c.fb_fd = fb_fd;
    c.raw_w = (int)vinfo.xres;
    c.raw_h = (int)vinfo.yres;
    c.stride_px = (int)(finfo.line_length / 4);
    c.fb_size = (size_t)finfo.line_length * (size_t)vinfo.yres;
    c.fb_mem = mmap(NULL, c.fb_size, PROT_READ | PROT_WRITE, MAP_SHARED, fb_fd, 0);
    if (c.fb_mem == MAP_FAILED) { close(fb_fd); return 1; }
    c.rotated = (c.raw_w < c.raw_h);
    c.w = c.rotated ? c.raw_h : c.raw_w;
    c.h = c.rotated ? c.raw_w : c.raw_h;
    c.buf = calloc((size_t)(c.w * c.h), sizeof(uint32_t));

    /* Give I2C multitouch / HID a brief moment if still probing */
    EvDev devs[MAX_EVDEVS];
    int ndevs = 0;
    int touch_cnt = 0;
    for (int tries = 0; tries < 10 && !g_stop; tries++) {
        for (int i = 0; i < ndevs; i++) close(devs[i].fd);
        ndevs = open_evdevs(devs);
        touch_cnt = 0;
        for (int i = 0; i < ndevs; i++) if (devs[i].is_touch) touch_cnt++;
        if (touch_cnt > 0) break;
        usleep(150000);
    }
    fprintf(stderr, "markydeck-pinpad: fb0=%s %dx%d (rotated=%d) evdevs=%d touch=%d\n",
            finfo.id, c.raw_w, c.raw_h, (int)c.rotated, ndevs, touch_cnt);
    struct pollfd pfds[MAX_EVDEVS];
    for (int i = 0; i < ndevs; i++) { pfds[i].fd = devs[i].fd; pfds[i].events = POLLIN; }

    char pin[MAX_PIN + 1] = {0};
    int pin_len = 0;
    int sel_idx = 4; /* center key '5' */
    int active_idx = -1;

    render_ui(&c, "ENTER TPM2 PIN", pin_len, sel_idx, active_idx);

    while (!g_stop) {
        if (!find_ask_prompt(sock_path, sizeof(sock_path), msg, sizeof(msg))) {
            break; /* prompt answered externally or completed */
        }
        int pr = poll(pfds, (nfds_t)ndevs, 200);
        if (pr <= 0) continue;

        bool dirty = false;
        bool submit = false;
        for (int i = 0; i < ndevs; i++) {
            if (pfds[i].fd < 0) continue;
            if (pfds[i].revents & (POLLHUP | POLLERR | POLLNVAL)) {
                close(devs[i].fd);
                devs[i].fd = -1;
                pfds[i].fd = -1;
                continue;
            }
            if (!(pfds[i].revents & POLLIN)) continue;
            struct input_event ie;
            while (read(devs[i].fd, &ie, sizeof(ie)) == (ssize_t)sizeof(ie)) {
                if (devs[i].is_touch) {
                    if (ie.type == EV_ABS && ie.code == ABS_MT_POSITION_X) devs[i].cur_x = ie.value;
                    else if (ie.type == EV_ABS && ie.code == ABS_MT_POSITION_Y) devs[i].cur_y = ie.value;
                    else if (ie.type == EV_KEY && ie.code == BTN_TOUCH) {
                        int px = (int)((int64_t)(devs[i].cur_x - devs[i].min_x) * c.raw_w / (devs[i].max_x - devs[i].min_x));
                        int py = (int)((int64_t)(devs[i].cur_y - devs[i].min_y) * c.raw_h / (devs[i].max_y - devs[i].min_y));
                        int lx = c.rotated ? py : px;
                        int ly = c.rotated ? (c.raw_w - 1 - px) : py;
                        int hit = hit_test(c.w, c.h, lx, ly);
                        if (ie.value == 1) {
                            devs[i].touching = true;
                            active_idx = hit;
                            if (hit >= 0) sel_idx = hit;
                            dirty = true;
                        } else if (ie.value == 0 && devs[i].touching) {
                            devs[i].touching = false;
                            int key_idx = active_idx;
                            active_idx = -1;
                            dirty = true;
                            if (key_idx >= 0) {
                                char k = KEYS[key_idx];
                                if (k >= '0' && k <= '9' && pin_len < MAX_PIN) pin[pin_len++] = k;
                                else if (k == '<' && pin_len > 0) pin[--pin_len] = '\0';
                                else if (k == '>') submit = true;
                            }
                        }
                    }
                } else if (ie.type == EV_KEY && ie.value == 1) {
                    int row = sel_idx / 3, col = sel_idx % 3;
                    if (ie.code == KEY_UP || ie.code == BTN_DPAD_UP) { row = (row + 3) % 4; sel_idx = row * 3 + col; dirty = true; }
                    else if (ie.code == KEY_DOWN || ie.code == BTN_DPAD_DOWN) { row = (row + 1) % 4; sel_idx = row * 3 + col; dirty = true; }
                    else if (ie.code == KEY_LEFT || ie.code == BTN_DPAD_LEFT) { col = (col + 2) % 3; sel_idx = row * 3 + col; dirty = true; }
                    else if (ie.code == KEY_RIGHT || ie.code == BTN_DPAD_RIGHT) { col = (col + 1) % 3; sel_idx = row * 3 + col; dirty = true; }
                    else if (ie.code == BTN_SOUTH) {
                        char k = KEYS[sel_idx];
                        if (k >= '0' && k <= '9' && pin_len < MAX_PIN) pin[pin_len++] = k;
                        else if (k == '<' && pin_len > 0) pin[--pin_len] = '\0';
                        else if (k == '>') submit = true;
                        dirty = true;
                    }
                    else if (ie.code == BTN_EAST || ie.code == KEY_BACKSPACE) { if (pin_len > 0) { pin[--pin_len] = '\0'; dirty = true; } }
                    else if (ie.code == BTN_START || ie.code == KEY_ENTER || ie.code == KEY_KPENTER) { submit = true; }
                    else if (ie.code >= KEY_1 && ie.code <= KEY_9 && pin_len < MAX_PIN) { pin[pin_len++] = (char)('1' + (ie.code - KEY_1)); dirty = true; }
                    else if (ie.code == KEY_0 && pin_len < MAX_PIN) { pin[pin_len++] = '0'; dirty = true; }
                }
            }
        }
        pin[pin_len] = '\0';
        if (submit && pin_len > 0) {
            reply_ask_password(sock_path, pin);
            memset(pin, 0, sizeof(pin));
            pin_len = 0;
            render_ui(&c, "UNLOCKING...", 0, sel_idx, -1);
            usleep(600000);
            dirty = true;
        } else if (dirty) {
            render_ui(&c, "ENTER TPM2 PIN", pin_len, sel_idx, active_idx);
        }
    }

    for (int i = 0; i < ndevs; i++) if (devs[i].fd >= 0) close(devs[i].fd);
    if (tty_fd >= 0) {
        ioctl(tty_fd, KDSETMODE, KD_TEXT);
        close(tty_fd);
    }
    munmap(c.fb_mem, c.fb_size);
    close(fb_fd);
    free(c.buf);
    return 0;
}
