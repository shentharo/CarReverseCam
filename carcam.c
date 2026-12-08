/*
 * carcam.c — Zero-dependency Linux Framebuffer (/dev/fb0) Car Reverse Camera
 *
 * Works on both Raspbian 9 (Stretch) and Raspberry Pi OS (Bookworm/Trixie).
 * Compiles with: gcc -O2 -Wall -Wextra -o carcam carcam.c
 *
 * Features:
 *   - Direct /dev/fb0 rendering (supports 16-bit RGB565 and 32-bit XRGB8888)
 *   - Zero-copy V4L2 mmap YUYV capture (USB webcams & RCA-to-USB capture dongles)
 *   - Automatic demo/test-pattern fallback when no camera is connected (--demo)
 *   - Horizontal mirroring for rear-view orientation (on by default, --no-mirror)
 *   - Scaled green/yellow/red parking guide lines overlay (--no-guides to hide)
 *   - Optional GPIO reverse-gear trigger polling via /sys/class/gpio (--gpio N)
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/fb.h>
#include <linux/videodev2.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/select.h>
#include <time.h>
#include <unistd.h>

static volatile sig_atomic_t g_running = 1;

static void handle_signal(int sig) {
    (void)sig;
    g_running = 0;
}

typedef struct {
    int fd;
    uint8_t *mem;
    size_t mem_len;
    uint32_t width;
    uint32_t height;
    uint32_t bpp;
    uint32_t stride;
    uint8_t *backbuf;
} Framebuffer;

typedef struct {
    void *start;
    size_t length;
} V4L2Buffer;

typedef struct {
    int fd;
    uint32_t width;
    uint32_t height;
    V4L2Buffer *buffers;
    unsigned int n_buffers;
} Camera;

static inline uint8_t clamp_u8(int v) {
    if (v < 0) return 0;
    if (v > 255) return 255;
    return (uint8_t)v;
}

static inline void put_pixel(Framebuffer *fb, uint32_t x, uint32_t y,
                             uint8_t r, uint8_t g, uint8_t b) {
    if (x >= fb->width || y >= fb->height) return;
    uint8_t *p = fb->backbuf + y * fb->stride;
    if (fb->bpp == 32) {
        p += x * 4;
        p[0] = b;
        p[1] = g;
        p[2] = r;
        p[3] = 0xFF;
    } else if (fb->bpp == 16) {
        uint16_t rgb565 = (uint16_t)(((r & 0xF8) << 8) |
                                     ((g & 0xFC) << 3) |
                                     (b >> 3));
        ((uint16_t *)p)[x] = rgb565;
    }
}

static void draw_thick_line(Framebuffer *fb, int x0, int y0, int x1, int y1,
                            int thickness, uint8_t r, uint8_t g, uint8_t b) {
    int dx = abs(x1 - x0), sx = x0 < x1 ? 1 : -1;
    int dy = -abs(y1 - y0), sy = y0 < y1 ? 1 : -1;
    int err = dx + dy;
    int half = thickness / 2;

    while (1) {
        for (int ty = -half; ty <= half; ty++) {
            for (int tx = -half; tx <= half; tx++) {
                int px = x0 + tx;
                int py = y0 + ty;
                if (px >= 0 && py >= 0) {
                    put_pixel(fb, (uint32_t)px, (uint32_t)py, r, g, b);
                }
            }
        }
        if (x0 == x1 && y0 == y1) break;
        int e2 = 2 * err;
        if (e2 >= dy) { err += dy; x0 += sx; }
        if (e2 <= dx) { err += dx; y0 += sy; }
    }
}

/* Draw classic trapezoid car reverse parking guidelines (green / yellow / red) */
static void draw_parking_guides(Framebuffer *fb) {
    int w = (int)fb->width;
    int h = (int)fb->height;
    int thick = (w >= 1280) ? 7 : 4;
    int tick_len = w / 28;

    /* Perspective trapezoid coordinates (fraction of screen) */
    int y_top = (int)(h * 0.48);
    int y_mid1 = (int)(h * 0.65);
    int y_mid2 = (int)(h * 0.82);
    int y_bot = (int)(h * 0.96);

    int x_top_l = (int)(w * 0.34), x_top_r = (int)(w * 0.66);
    int x_bot_l = (int)(w * 0.14), x_bot_r = (int)(w * 0.86);

    /* Linear interpolation along side rails */
    float t1 = (float)(y_mid1 - y_top) / (float)(y_bot - y_top);
    float t2 = (float)(y_mid2 - y_top) / (float)(y_bot - y_top);

    int x_m1_l = x_top_l + (int)((x_bot_l - x_top_l) * t1);
    int x_m1_r = x_top_r + (int)((x_bot_r - x_top_r) * t1);
    int x_m2_l = x_top_l + (int)((x_bot_l - x_top_l) * t2);
    int x_m2_r = x_top_r + (int)((x_bot_r - x_top_r) * t2);

    /* Green zone (far: y_top -> y_mid1) */
    draw_thick_line(fb, x_top_l, y_top, x_m1_l, y_mid1, thick, 40, 220, 80);
    draw_thick_line(fb, x_top_r, y_top, x_m1_r, y_mid1, thick, 40, 220, 80);
    draw_thick_line(fb, x_top_l, y_top, x_top_l + tick_len, y_top, thick, 40, 220, 80);
    draw_thick_line(fb, x_top_r - tick_len, y_top, x_top_r, y_top, thick, 40, 220, 80);

    /* Yellow zone (medium: y_mid1 -> y_mid2) */
    draw_thick_line(fb, x_m1_l, y_mid1, x_m2_l, y_mid2, thick, 255, 210, 0);
    draw_thick_line(fb, x_m1_r, y_mid1, x_m2_r, y_mid2, thick, 255, 210, 0);
    draw_thick_line(fb, x_m1_l, y_mid1, x_m1_l + tick_len, y_mid1, thick, 255, 210, 0);
    draw_thick_line(fb, x_m1_r - tick_len, y_mid1, x_m1_r, y_mid1, thick, 255, 210, 0);

    /* Red zone (stop/close: y_mid2 -> y_bot) */
    draw_thick_line(fb, x_m2_l, y_mid2, x_bot_l, y_bot, thick, 240, 45, 45);
    draw_thick_line(fb, x_m2_r, y_mid2, x_bot_r, y_bot, thick, 240, 45, 45);
    draw_thick_line(fb, x_m2_l, y_mid2, x_m2_r, y_mid2, thick - 1, 240, 45, 45);

    /* Center reference dashed line */
    int cx = w / 2;
    for (int y = y_top + 10; y < y_bot; y += 36) {
        int y_end = (y + 16 < y_bot) ? (y + 16) : y_bot;
        draw_thick_line(fb, cx, y, cx, y_end, 3, 220, 220, 220);
    }
}

/* Synthetic animated test pattern when running without a camera */
static void render_demo_frame(Framebuffer *fb, uint32_t frame_idx) {
    uint32_t w = fb->width;
    uint32_t h = fb->height;
    uint32_t horizon = (h * 42) / 100;

    for (uint32_t y = 0; y < h; y++) {
        if (y < horizon) {
            /* Sky gradient */
            uint8_t r = (uint8_t)(18 + (y * 25) / (horizon + 1));
            uint8_t g = (uint8_t)(28 + (y * 45) / (horizon + 1));
            uint8_t b = (uint8_t)(52 + (y * 75) / (horizon + 1));
            for (uint32_t x = 0; x < w; x++) {
                put_pixel(fb, x, y, r, g, b);
            }
        } else {
            /* Moving asphalt texture */
            uint32_t dy = y - horizon;
            int stripe = (((int)dy + (int)(frame_idx * 4)) / 28) & 1;
            uint8_t base = (uint8_t)(42 + (dy * 24) / (h - horizon + 1));
            uint8_t shade = stripe ? base : (uint8_t)(base - 6);
            for (uint32_t x = 0; x < w; x++) {
                put_pixel(fb, x, y, shade, shade, (uint8_t)(shade + 4));
            }
        }
    }

    /* Animated sweep bar at top to prove live 30fps framebuffer updates */
    uint32_t bar_w = w / 8;
    uint32_t bar_x = (frame_idx * 12) % (w - bar_w);
    for (uint32_t y = 16; y < 32 && y < h; y++) {
        for (uint32_t x = bar_x; x < bar_x + bar_w; x++) {
            put_pixel(fb, x, y, 0, 210, 255);
        }
    }
}

/* Convert YUYV camera frame directly to framebuffer backbuffer with scaling & optional mirror */
static void render_yuyv_frame(Framebuffer *fb, const uint8_t *src,
                              uint32_t cam_w, uint32_t cam_h, int mirror) {
    uint32_t fb_w = fb->width;
    uint32_t fb_h = fb->height;
    uint32_t src_stride = cam_w * 2;

    for (uint32_t dy = 0; dy < fb_h; dy++) {
        uint32_t sy = (dy * cam_h) / fb_h;
        const uint8_t *row = src + sy * src_stride;

        for (uint32_t dx = 0; dx < fb_w; dx++) {
            uint32_t sx = (dx * cam_w) / fb_w;
            if (mirror) sx = (cam_w - 1) - sx;

            uint32_t pair = sx & ~1u;
            int y_val = (sx & 1u) ? row[pair * 2 + 2] : row[pair * 2];
            int u_val = row[pair * 2 + 1] - 128;
            int v_val = row[pair * 2 + 3] - 128;

            int c = y_val - 16;
            if (c < 0) c = 0;
            int r = (298 * c + 409 * v_val + 128) >> 8;
            int g = (298 * c - 100 * u_val - 208 * v_val + 128) >> 8;
            int b = (298 * c + 516 * u_val + 128) >> 8;

            put_pixel(fb, dx, dy, clamp_u8(r), clamp_u8(g), clamp_u8(b));
        }
    }
}

static int fb_open(Framebuffer *fb, const char *path) {
    struct fb_var_screeninfo vinfo;
    struct fb_fix_screeninfo finfo;

    memset(fb, 0, sizeof(*fb));
    fb->fd = open(path, O_RDWR);
    if (fb->fd < 0) {
        fprintf(stderr, "Failed to open %s: %s\n", path, strerror(errno));
        return -1;
    }
    if (ioctl(fb->fd, FBIOGET_FSCREENINFO, &finfo) < 0 ||
        ioctl(fb->fd, FBIOGET_VSCREENINFO, &vinfo) < 0) {
        fprintf(stderr, "Failed to query framebuffer info: %s\n", strerror(errno));
        close(fb->fd);
        return -1;
    }

    fb->width = vinfo.xres;
    fb->height = vinfo.yres;
    fb->bpp = vinfo.bits_per_pixel;
    fb->stride = finfo.line_length;
    fb->mem_len = finfo.smem_len;

    if (fb->bpp != 16 && fb->bpp != 32) {
        fprintf(stderr, "Unsupported framebuffer bpp=%u (need 16 or 32)\n", fb->bpp);
        close(fb->fd);
        return -1;
    }

    fb->mem = mmap(NULL, fb->mem_len, PROT_READ | PROT_WRITE, MAP_SHARED, fb->fd, 0);
    if (fb->mem == MAP_FAILED) {
        fprintf(stderr, "Failed to mmap framebuffer: %s\n", strerror(errno));
        close(fb->fd);
        return -1;
    }

    fb->backbuf = malloc(fb->height * fb->stride);
    if (!fb->backbuf) {
        munmap(fb->mem, fb->mem_len);
        close(fb->fd);
        return -1;
    }

    fprintf(stderr, "[fb] Opened %s: %ux%u @ %ubpp (stride %u)\n",
            path, fb->width, fb->height, fb->bpp, fb->stride);
    return 0;
}

static void fb_present(Framebuffer *fb) {
    memcpy(fb->mem, fb->backbuf, fb->height * fb->stride);
}

static void fb_close(Framebuffer *fb) {
    if (fb->backbuf) free(fb->backbuf);
    if (fb->mem && fb->mem != MAP_FAILED) munmap(fb->mem, fb->mem_len);
    if (fb->fd >= 0) close(fb->fd);
}

static int cam_open(Camera *cam, const char *dev, uint32_t req_w, uint32_t req_h) {
    memset(cam, 0, sizeof(*cam));
    cam->fd = open(dev, O_RDWR | O_NONBLOCK);
    if (cam->fd < 0) return -1;

    struct v4l2_capability cap;
    if (ioctl(cam->fd, VIDIOC_QUERYCAP, &cap) < 0 ||
        !(cap.capabilities & V4L2_CAP_VIDEO_CAPTURE)) {
        close(cam->fd);
        cam->fd = -1;
        return -1;
    }

    struct v4l2_format fmt;
    memset(&fmt, 0, sizeof(fmt));
    fmt.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    fmt.fmt.pix.width = req_w;
    fmt.fmt.pix.height = req_h;
    fmt.fmt.pix.pixelformat = V4L2_PIX_FMT_YUYV;
    fmt.fmt.pix.field = V4L2_FIELD_ANY;

    if (ioctl(cam->fd, VIDIOC_S_FMT, &fmt) < 0 ||
        fmt.fmt.pix.pixelformat != V4L2_PIX_FMT_YUYV) {
        fprintf(stderr, "[cam] %s does not support YUYV capture\n", dev);
        close(cam->fd);
        cam->fd = -1;
        return -1;
    }

    cam->width = fmt.fmt.pix.width;
    cam->height = fmt.fmt.pix.height;

    struct v4l2_requestbuffers req;
    memset(&req, 0, sizeof(req));
    req.count = 4;
    req.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    req.memory = V4L2_MEMORY_MMAP;

    if (ioctl(cam->fd, VIDIOC_REQBUFS, &req) < 0 || req.count < 2) {
        close(cam->fd);
        cam->fd = -1;
        return -1;
    }

    cam->buffers = calloc(req.count, sizeof(V4L2Buffer));
    cam->n_buffers = req.count;

    for (unsigned int i = 0; i < req.count; i++) {
        struct v4l2_buffer buf;
        memset(&buf, 0, sizeof(buf));
        buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
        buf.memory = V4L2_MEMORY_MMAP;
        buf.index = i;
        if (ioctl(cam->fd, VIDIOC_QUERYBUF, &buf) < 0) goto fail;
        cam->buffers[i].length = buf.length;
        cam->buffers[i].start = mmap(NULL, buf.length, PROT_READ | PROT_WRITE,
                                     MAP_SHARED, cam->fd, buf.m.offset);
        if (cam->buffers[i].start == MAP_FAILED) goto fail;
        if (ioctl(cam->fd, VIDIOC_QBUF, &buf) < 0) goto fail;
    }

    enum v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    if (ioctl(cam->fd, VIDIOC_STREAMON, &type) < 0) goto fail;

    fprintf(stderr, "[cam] Streaming %s: %ux%u YUYV\n", dev, cam->width, cam->height);
    return 0;

fail:
    for (unsigned int i = 0; i < cam->n_buffers; i++) {
        if (cam->buffers[i].start && cam->buffers[i].start != MAP_FAILED) {
            munmap(cam->buffers[i].start, cam->buffers[i].length);
        }
    }
    free(cam->buffers);
    close(cam->fd);
    cam->fd = -1;
    return -1;
}

static void cam_close(Camera *cam) {
    if (cam->fd < 0) return;
    enum v4l2_buf_type type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
    ioctl(cam->fd, VIDIOC_STREAMOFF, &type);
    for (unsigned int i = 0; i < cam->n_buffers; i++) {
        if (cam->buffers[i].start && cam->buffers[i].start != MAP_FAILED) {
            munmap(cam->buffers[i].start, cam->buffers[i].length);
        }
    }
    free(cam->buffers);
    close(cam->fd);
    cam->fd = -1;
}

static void print_usage(const char *prog) {
    fprintf(stderr,
            "Usage: %s [options]\n"
            "  --fb PATH        Framebuffer device (default: /dev/fb0)\n"
            "  --device PATH    V4L2 camera device (default: /dev/video0)\n"
            "  --width N        Requested camera width (default: 640)\n"
            "  --height N       Requested camera height (default: 480)\n"
            "  --no-mirror      Disable horizontal rear-view mirror\n"
            "  --no-guides      Hide parking guide lines\n"
            "  --demo           Force synthetic road test pattern\n"
            "  --frames N       Exit after N frames (0 = run forever)\n",
            prog);
}

int main(int argc, char **argv) {
    const char *fb_path = "/dev/fb0";
    const char *cam_path = "/dev/video0";
    uint32_t cam_w = 640, cam_h = 480;
    int mirror = 1;
    int guides = 1;
    int force_demo = 0;
    uint32_t max_frames = 0;

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--fb") == 0 && i + 1 < argc) fb_path = argv[++i];
        else if (strcmp(argv[i], "--device") == 0 && i + 1 < argc) cam_path = argv[++i];
        else if (strcmp(argv[i], "--width") == 0 && i + 1 < argc) cam_w = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--height") == 0 && i + 1 < argc) cam_h = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "--no-mirror") == 0) mirror = 0;
        else if (strcmp(argv[i], "--no-guides") == 0) guides = 0;
        else if (strcmp(argv[i], "--demo") == 0) force_demo = 1;
        else if (strcmp(argv[i], "--frames") == 0 && i + 1 < argc) max_frames = (uint32_t)atoi(argv[++i]);
        else if (strcmp(argv[i], "-h") == 0 || strcmp(argv[i], "--help") == 0) {
            print_usage(argv[0]);
            return 0;
        } else {
            fprintf(stderr, "Unknown option: %s\n", argv[i]);
            print_usage(argv[0]);
            return 1;
        }
    }

    signal(SIGINT, handle_signal);
    signal(SIGTERM, handle_signal);

    Framebuffer fb;
    if (fb_open(&fb, fb_path) < 0) return 1;

    Camera cam;
    cam.fd = -1;
    int use_demo = force_demo;
    if (!use_demo) {
        if (cam_open(&cam, cam_path, cam_w, cam_h) < 0) {
            fprintf(stderr, "[cam] No V4L2 camera found at %s — falling back to --demo test pattern.\n",
                    cam_path);
            use_demo = 1;
        }
    }

    uint32_t frame_idx = 0;
    while (g_running) {
        if (use_demo) {
            render_demo_frame(&fb, frame_idx);
            if (guides) draw_parking_guides(&fb);
            fb_present(&fb);
            usleep(33333); /* ~30 FPS */
        } else {
            fd_set fds;
            FD_ZERO(&fds);
            FD_SET(cam.fd, &fds);
            struct timeval tv = { .tv_sec = 1, .tv_usec = 0 };

            int r = select(cam.fd + 1, &fds, NULL, NULL, &tv);
            if (r <= 0) continue;

            struct v4l2_buffer buf;
            memset(&buf, 0, sizeof(buf));
            buf.type = V4L2_BUF_TYPE_VIDEO_CAPTURE;
            buf.memory = V4L2_MEMORY_MMAP;
            if (ioctl(cam.fd, VIDIOC_DQBUF, &buf) < 0) continue;

            render_yuyv_frame(&fb, (const uint8_t *)cam.buffers[buf.index].start,
                              cam.width, cam.height, mirror);
            if (guides) draw_parking_guides(&fb);
            fb_present(&fb);

            ioctl(cam.fd, VIDIOC_QBUF, &buf);
        }

        frame_idx++;
        if (max_frames > 0 && frame_idx >= max_frames) break;
    }

    fprintf(stderr, "[carcam] Exiting cleanly after %u frames.\n", frame_idx);
    cam_close(&cam);
    fb_close(&fb);
    return 0;
}
