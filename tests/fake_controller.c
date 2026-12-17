/*
 * Stand-ins for libMaaCore.so's screenshots and for the OpenCV it loads, for tests/test_server_wait_hook.py (DESIGN 7.3).
 * Built twice: with -DFAKE_OPENCV as the OpenCV library, else as libMaaCore.so linked against it (the hook finds
 * cv::Mat::~Mat and cv::getVersionMajor through MaaCore's dependencies, as with the real ones). tests/fake_maacore_driver.c
 * loads the core the way maa-cli loads MaaCore and calls fake_run().
 *
 * OpenCV part: cv::Mat in OpenCV 4's layout, a C++-like object with pointers into itself (size.p at rows, step.p at
 * step.buf, so a bitwise copy elsewhere is caught), constructed only by fake_mat_make into a slot it is given and
 * destroyed only by cv::Mat::~Mat (exported) or fake_mat_destroy (the same). Each Mat carries a token that is never
 * freed: destroying one twice, or one whose self pointers do not point into it, counts as an error. Built with
 * -DFAKE_CV_MAJOR=5 it says it is OpenCV 5; with -DFAKE_NO_MAT_DESTROY it has no cv::Mat::~Mat.
 *
 * Core part: asst::Controller::get_image(bool), returning a cv::Mat through the hidden pointer (a C function with the
 * slot as its first parameter, as clang's x86-64 code calls it), and asst::InstHelper::need_exit() const, which takes
 * the Controller's `this` (InstHelper is its base at offset 0). fake_run makes `looks` calls of get_image through the
 * PLT, as MaaCore's tasks do, checks each picture it gets and destroys it. With -DFAKE_NO_NEED_EXIT there is no
 * need_exit.
 *
 * Pictures (drawn at 1280x720 and scaled to the size asked for): a light page; screenshots in `bands` (1-based numbers,
 * like 2-6,9) show the game's server wait over it: the bottom from y 610 darkened, the diamond outline (|dx| + |dy|
 * from 23 to 27 around 640,665), a fainter second diamond and a block of text to the right.
 * Arguments, `key=value`: looks (default 3); bands; look (full, fade, faint: the band at full strength, half faded in,
 * barely there; dim, dark: the outline fading out over a band that stays dark, at 140 and at 110); size (WxH, default 1280x720); type (8UC3, 8UC1, 8UC4, 32FC3); dims (2, or 3 for a 3-dimensional Mat);
 * roi (1: a sub-matrix of a wider picture, its step longer than a row); magic (bad: not OpenCV's magic number); page
 * (light, or one that is no band: white-diamond (a white outline on the light page), ring (a white circle on the
 * darkened bottom), yellow (a yellow diamond outline on the darkened bottom), filled (a white filled diamond on it));
 * stop_at (need_exit answers true from that screenshot on).
 *
 * Prints: shots (screenshots taken), got (the screenshot number of each look), band_seen (looks that got the band),
 * constructed, destroyed, errors (what went wrong, comma separated), need_exit (calls), wrong_this (calls of
 * get_image or need_exit with another `this`).
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define EXPORT __attribute__((visibility("default"), noinline))

/* cv::Mat of OpenCV 4, 64-bit. */
struct mat {
    int flags;
    int dims;
    int rows;
    int cols;
    unsigned char *data;
    const unsigned char *datastart;
    const unsigned char *dataend;
    const unsigned char *datalimit;
    void *allocator;
    void *u;
    int *size_p;
    size_t *step_p;
    size_t step_buf[2];
};
_Static_assert(sizeof(struct mat) == 96, "cv::Mat is 96 bytes");

struct token {
    int live;
    int shot;
    unsigned char *block; /* the allocation behind data */
    size_t *steps;        /* step.p of a Mat of more than two dimensions */
};

#define MAGIC 0x42FF0000

EXPORT int fake_mat_make(void *slot, int rows, int cols, int type, int dims, int shot, int roi, int bad_magic);
EXPORT void fake_mat_destroy(void *mat);
EXPORT void fake_cv_counts(int *constructed, int *destroyed, char *errors, size_t size);

#ifdef FAKE_OPENCV

#ifndef FAKE_CV_MAJOR
#define FAKE_CV_MAJOR 4
#endif

EXPORT int cv_major(void) __asm__("_ZN2cv15getVersionMajorEv");
#ifndef FAKE_NO_MAT_DESTROY
EXPORT void mat_destructor(void *mat) __asm__("_ZN2cv3MatD1Ev");
#endif

static int constructed;
static int destroyed;
static char errors[400];

static void error(const char *what)
{
    if (strstr(errors, what) == NULL && strlen(errors) + strlen(what) + 2 < sizeof errors) {
        strcat(errors, errors[0] != '\0' ? "," : "");
        strcat(errors, what);
    }
}

int cv_major(void)
{
    return FAKE_CV_MAJOR;
}

static size_t channels_of(int type)
{
    switch (type) {
    case 0: /* 8UC1 */
        return 1;
    case 16: /* 8UC3 */
        return 3;
    case 24: /* 8UC4 */
        return 4;
    case 21: /* 32FC3 */
        return 12;
    default:
        return 3;
    }
}

/* Constructs a Mat in `slot`, which must be raw memory (never constructed, or destroyed). Returns the element size. */
int fake_mat_make(void *slot, int rows, int cols, int type, int dims, int shot, int roi, int bad_magic)
{
    struct mat *mat = slot;
    struct token *token = calloc(1, sizeof *token);
    size_t element = channels_of(type);
    size_t wide = (size_t)cols + (roi ? 96 : 0);
    size_t step = wide * element;
    token->block = malloc(step * (size_t)(rows + (roi ? 8 : 0)) + 64);
    token->live = 1;
    token->shot = shot;
    memset(mat, 0, sizeof *mat);
    mat->flags = (bad_magic ? 0x12340000 : MAGIC) | type | (roi ? 0 : 0x4000);
    mat->dims = dims;
    mat->rows = rows;
    mat->cols = cols;
    mat->datastart = token->block;
    mat->data = token->block + (roi ? step * 4 + 32 * element : 0);
    mat->size_p = &mat->rows;
    mat->step_p = mat->step_buf;
    mat->step_buf[0] = step;
    mat->step_buf[1] = element;
    if (dims > 2) {
        token->steps = calloc(3, sizeof(size_t));
        mat->step_p = token->steps;
    }
    mat->datalimit = token->block + step * (size_t)(rows + (roi ? 8 : 0));
    mat->dataend = mat->data + (size_t)(rows - 1) * step + (size_t)cols * element;
    mat->u = token;
    ++constructed;
    return (int)element;
}

void fake_mat_destroy(void *slot)
{
    struct mat *mat = slot;
    struct token *token = mat->u;
    if (mat->size_p != &mat->rows || (mat->dims <= 2 && mat->step_p != mat->step_buf)) {
        error("a Mat whose self pointers point elsewhere (copied bitwise) was destroyed");
        return;
    }
    if (token == NULL || token->live != 1) {
        error("a Mat was destroyed twice");
        return;
    }
    token->live = 0;
    free(token->block);
    free(token->steps);
    ++destroyed;
    memset(mat, 0xA5, sizeof *mat); /* a slot used again before it is constructed shows */
}

#ifndef FAKE_NO_MAT_DESTROY
void mat_destructor(void *mat)
{
    fake_mat_destroy(mat);
}
#endif

void fake_cv_counts(int *made, int *gone, char *text, size_t size)
{
    *made = constructed;
    *gone = destroyed;
    snprintf(text, size, "%s", errors);
}

#else /* the core */

EXPORT void *get_image(void *slot, void *self, bool raw) __asm__("_ZN4asst10Controller9get_imageEb");
#ifndef FAKE_NO_NEED_EXIT
EXPORT bool need_exit(const void *self) __asm__("_ZNK4asst10InstHelper9need_exitEv");
#endif
EXPORT int fake_run(int argc, char **argv);

struct assistant {
    bool stop;
};

/* asst::InstHelper: its vtable, then the Assistant; Controller derives from it at offset 0. */
struct inst_helper {
    const void *vtable;
    struct assistant *inst;
};

struct controller {
    struct inst_helper base;
    int shots;
};

static struct assistant assistant;
static struct controller controller = {{"vtable", &assistant}, 0};

static struct {
    int looks;
    char bands[200];
    char look[16];
    int width;
    int height;
    int type;
    int dims;
    int roi;
    int bad_magic;
    char page[24];
    int stop_at;
    int need_exit_calls;
    int wrong_this;
    char errors[300];
} fake = {3, "", "full", 1280, 720, 16, 2, 0, 0, "light", 0, 0, 0, ""};

static void error(const char *what)
{
    if (strstr(fake.errors, what) == NULL && strlen(fake.errors) + strlen(what) + 2 < sizeof fake.errors) {
        strcat(fake.errors, fake.errors[0] != '\0' ? "," : "");
        strcat(fake.errors, what);
    }
}

static bool in_bands(int shot)
{
    for (const char *cursor = fake.bands; *cursor != '\0';) {
        int from = atoi(cursor);
        int to = from;
        const char *dash = strchr(cursor, '-');
        const char *comma = strchr(cursor, ',');
        if (dash != NULL && (comma == NULL || dash < comma)) {
            to = atoi(dash + 1);
        }
        if (shot >= from && shot <= to) {
            return true;
        }
        if (comma == NULL) {
            break;
        }
        cursor = comma + 1;
    }
    return false;
}

static int absolute(int value)
{
    return value < 0 ? -value : value;
}

enum page {
    PAGE_LIGHT,
    PAGE_WHITE_DIAMOND,
    PAGE_RING,
    PAGE_YELLOW,
    PAGE_FILLED,
};
static enum page page_kind;
static double band_keep;
static int band_outline;

/* The colour (B, G, R) of a point given at 1280x720. */
static void colour(int x, int y, bool band, unsigned char out[3])
{
    /* A light page with a little texture. */
    int grey = 170 + ((x / 7 + y / 5) % 9);
    out[0] = (unsigned char)grey, out[1] = (unsigned char)grey, out[2] = (unsigned char)(grey - 6);
    bool darkened = band || page_kind == PAGE_RING || page_kind == PAGE_YELLOW || page_kind == PAGE_FILLED;
    if (darkened && y >= 610) {
        for (int index = 0; index < 3; ++index) {
            out[index] = (unsigned char)(out[index] * band_keep);
        }
    }
    int dx = x - 640, dy = y - 665;
    int l1 = absolute(dx) + absolute(dy);
    if (band) {
        if (l1 >= 23 && l1 <= 27) {
            memset(out, band_outline, 3);
        } else if (l1 >= 44 && l1 <= 46) {
            memset(out, 90, 3); /* the second, fainter diamond */
        } else if (x >= 730 && x <= 950 && y >= 655 && y <= 678 && (x / 3) % 3 != 0) {
            memset(out, 150, 3); /* text */
        }
        return;
    }
    switch (page_kind) {
    case PAGE_WHITE_DIAMOND:
        if (l1 >= 23 && l1 <= 27) {
            memset(out, 255, 3);
        }
        break;
    case PAGE_RING:
        if (dx * dx + dy * dy >= 23 * 23 && dx * dx + dy * dy <= 27 * 27) {
            memset(out, 255, 3);
        }
        break;
    case PAGE_YELLOW:
        if (l1 >= 23 && l1 <= 27) {
            out[0] = 20, out[1] = 210, out[2] = 250;
        }
        break;
    case PAGE_FILLED:
        if (l1 <= 27) {
            memset(out, 255, 3);
        }
        break;
    case PAGE_LIGHT:
        break;
    }
}

static void draw(struct mat *mat, int element, bool band)
{
    for (int row = 0; row < mat->rows; ++row) {
        unsigned char *line = mat->data + (size_t)row * mat->step_buf[0];
        for (int column = 0; column < mat->cols; ++column) {
            unsigned char bgr[3];
            colour(column * 1280 / mat->cols, row * 720 / mat->rows, band, bgr);
            unsigned char *pixel = line + (size_t)column * (size_t)element;
            if (element == 1) {
                pixel[0] = (unsigned char)((bgr[0] + bgr[1] + bgr[2]) / 3);
            } else if (element >= 3 && element <= 4) {
                memcpy(pixel, bgr, 3);
                if (element == 4) {
                    pixel[3] = 255;
                }
            } else {
                memset(pixel, 0, (size_t)element); /* floats: never read by the hook */
            }
        }
    }
}

void *get_image(void *slot, void *self, bool raw)
{
    if (self != &controller || raw) {
        ++fake.wrong_this;
    }
    int shot = ++controller.shots;
    if (fake.stop_at > 0 && shot >= fake.stop_at) {
        assistant.stop = true;
    }
    int element = fake_mat_make(slot, fake.height, fake.width, fake.type, fake.dims, shot, fake.roi, fake.bad_magic);
    draw(slot, element, in_bands(shot));
    return slot;
}

#ifndef FAKE_NO_NEED_EXIT
bool need_exit(const void *self)
{
    ++fake.need_exit_calls;
    const struct inst_helper *helper = self;
    if (self != &controller.base) {
        ++fake.wrong_this;
        return false;
    }
    return helper->inst != NULL && helper->inst->stop;
}
#endif

static bool is_key(const char *argument, size_t length, const char *name)
{
    return strlen(name) == length && strncmp(argument, name, length) == 0;
}

static void configure(int argc, char **argv)
{
    for (int index = 0; index < argc; ++index) {
        const char *equals = strchr(argv[index], '=');
        if (equals == NULL) {
            continue;
        }
        size_t key = (size_t)(equals - argv[index]);
        const char *value = equals + 1;
        if (is_key(argv[index], key, "looks")) {
            fake.looks = atoi(value);
        } else if (is_key(argv[index], key, "bands")) {
            snprintf(fake.bands, sizeof fake.bands, "%s", value);
        } else if (is_key(argv[index], key, "look")) {
            snprintf(fake.look, sizeof fake.look, "%s", value);
        } else if (is_key(argv[index], key, "size")) {
            sscanf(value, "%dx%d", &fake.width, &fake.height);
        } else if (is_key(argv[index], key, "type")) {
            fake.type = strcmp(value, "8UC1") == 0 ? 0 : strcmp(value, "8UC4") == 0 ? 24 : strcmp(value, "32FC3") == 0 ? 21 : 16;
        } else if (is_key(argv[index], key, "dims")) {
            fake.dims = atoi(value);
        } else if (is_key(argv[index], key, "roi")) {
            fake.roi = atoi(value);
        } else if (is_key(argv[index], key, "magic")) {
            fake.bad_magic = strcmp(value, "bad") == 0;
        } else if (is_key(argv[index], key, "page")) {
            snprintf(fake.page, sizeof fake.page, "%s", value);
        } else if (is_key(argv[index], key, "stop_at")) {
            fake.stop_at = atoi(value);
        }
    }
}

int fake_run(int argc, char **argv)
{
    configure(argc, argv);
    static const char *const pages[] = {"light", "white-diamond", "ring", "yellow", "filled"};
    for (size_t index = 0; index < sizeof pages / sizeof pages[0]; ++index) {
        if (strcmp(fake.page, pages[index]) == 0) {
            page_kind = (enum page)index;
        }
    }
    /* The band's darkening and the outline's grey: full, half faded in, barely there, and the outline fading out over a
       band that stays dark (dim: still brighter than mid grey, dark: not). */
    static const struct {
        const char *name;
        double keep;
        int outline;
    } looks[] = {{"full", 0.3, 255}, {"fade", 0.6, 200}, {"faint", 0.88, 168}, {"dim", 0.3, 140}, {"dark", 0.3, 110}};
    for (size_t index = 0; index < sizeof looks / sizeof looks[0]; ++index) {
        if (strcmp(fake.look, looks[index].name) == 0) {
            band_keep = looks[index].keep;
            band_outline = looks[index].outline;
        }
    }
    char got[400] = "";
    int band_seen = 0;
    for (int look = 0; look < fake.looks; ++look) {
        /* The caller's return slot: raw memory until get_image has constructed the picture in it. */
        _Alignas(16) unsigned char slot[sizeof(struct mat)];
        memset(slot, 0x5A, sizeof slot);
        void *returned = get_image(slot, &controller, false);
        struct mat *mat = (struct mat *)slot;
        struct token *token = mat->u;
        if (returned != slot) {
            error("get_image did not return its slot");
        }
        if (mat->size_p != &mat->rows || (mat->dims <= 2 && mat->step_p != mat->step_buf)) {
            error("the picture in the slot points elsewhere (copied bitwise)");
            continue;
        }
        if (token == NULL || token->live != 1) {
            error("the picture in the slot was destroyed");
            continue;
        }
        snprintf(got + strlen(got), sizeof got - strlen(got), "%s%d", look > 0 ? "," : "", token->shot);
        band_seen += in_bands(token->shot);
        fake_mat_destroy(slot);
    }
    int constructed = 0, destroyed = 0;
    char cv_errors[400];
    fake_cv_counts(&constructed, &destroyed, cv_errors, sizeof cv_errors);
    if (cv_errors[0] != '\0') {
        error(cv_errors);
    }
    printf("shots=%d\ngot=%s\nband_seen=%d\nconstructed=%d\ndestroyed=%d\nerrors=%s\nneed_exit=%d\nwrong_this=%d\n", controller.shots, got, band_seen, constructed, destroyed, fake.errors, fake.need_exit_calls, fake.wrong_this);
    fflush(stdout);
    return 0;
}

#endif
