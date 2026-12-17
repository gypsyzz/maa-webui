/*
 * The wait for the game's server (DESIGN 7.3): the part of the preloaded hook (synthesis_hook.h) that every maa run of
 * the web UI loads. With MAA_WEBUI_SERVER_WAIT=1 MaaCore never sees a screenshot taken while the game waits for its
 * server.
 *
 * While a request to the server is under way, the game shows a dark band over the bottom of the screen with a white
 * diamond outline (centre 640,665 at 1280x720) for exactly as long as the request takes; the page under it stays the
 * old one. MaaCore waits for it (task LoadingText) in about 20 of its tasks; everywhere else it counts its looks while
 * the band is up and sometimes gives up. Every screenshot of every task goes through asst::Controller::get_image(bool),
 * which libMaaCore.so calls through its PLT, so the definition below takes its place: it calls the original and, while
 * the picture shows the band, waits and takes a new one, so MaaCore's looks start counting when the server has
 * answered. It returns the first picture without the band; after 60 s of band in one go it returns the pictures as
 * they are (one WARN line) until one without the band comes; on Stop (InstHelper::need_exit) at once. A wait of 5 s or
 * longer gets one INFO line.
 *
 * ABI (MaaCore v6.23.4 for x86-64: clang, libc++, OpenCV 4.12), as its machine code shows it:
 *   - get_image returns a cv::Mat, which has a copy constructor and a destructor, so the caller passes the address of
 *     the return slot as a hidden first argument (rdi), `this` second (rsi), the bool third (edx), and gets the slot's
 *     address back (rax). A C function with the slot as its first parameter and returning it has that calling
 *     sequence. The Mat is constructed in the slot by the original only and never copied (its size and step pointers
 *     point into the Mat itself); a picture that is thrown away is destroyed with cv::Mat::~Mat() of the loaded OpenCV
 *     before the original constructs the next one in the same slot.
 *   - Controller derives from InstHelper (private, the only base, at offset 0: its typeinfo, its constructor and the
 *     need_exit inlined into get_image all read the Assistant pointer at this + 8), so the Controller's `this` is the
 *     InstHelper's that need_exit takes.
 *   - cv::Mat of OpenCV 4 (64-bit): int flags, dims, rows, cols; data, datastart, dataend, datalimit, allocator, u;
 *     MatSize (int *p, pointing at rows); MatStep (size_t *p, pointing at its own buf; size_t buf[2]); 96 bytes. Read at
 *     those offsets only when OpenCV says it is version 4, and per picture only when the magic number and the two self
 *     pointers are where this layout puts them; anything unexpected in a picture means "not the band".
 * Elsewhere the hidden pointer is not the first argument (x8 on AArch64), so nothing is defined there and MaaCore's own
 * get_image stays; the web UI does not ask for the wait on other machines.
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "synthesis_hook.h"

#if defined(__x86_64__)

#define WAIT_VARIABLE "MAA_WEBUI_SERVER_WAIT"
/* For the tests only: "<pause ms>,<limit ms>,<log ms>" instead of 250,60000,5000. */
#define TIMES_VARIABLE "MAA_WEBUI_SERVER_WAIT_TIMES"
#define PREFIX "server wait"
#define CORE_LIBRARY "libMaaCore.so"

#define NAME_GET_IMAGE "_ZN4asst10Controller9get_imageEb"
#define NAME_NEED_EXIT "_ZNK4asst10InstHelper9need_exitEv"
/* OpenCV's, found through libMaaCore.so's own dependencies. */
#define NAME_MAT_DESTROY "_ZN2cv3MatD1Ev"
#define NAME_CV_MAJOR "_ZN2cv15getVersionMajorEv"

typedef void *(*get_image_fn)(void *slot, void *controller, bool raw);
typedef bool (*need_exit_fn)(const void *inst_helper);
typedef void (*mat_destroy_fn)(void *mat);
typedef int (*cv_major_fn)(void);

/* cv::Mat of OpenCV 4 (modules/core/include/opencv2/core/mat.hpp), byte offsets on a 64-bit build. */
enum {
    MAT_FLAGS = 0,
    MAT_DIMS = 4,
    MAT_ROWS = 8,
    MAT_COLS = 12,
    MAT_DATA = 16,
    MAT_DATASTART = 24,
    MAT_DATAEND = 32,
    MAT_DATALIMIT = 40,
    MAT_SIZE_P = 64,
    MAT_STEP_P = 72,
    MAT_STEP_BUF = 80,
};
#define MAT_MAGIC 0x42FF0000u
#define MAT_MAGIC_MASK 0xFFFF0000u
#define MAT_TYPE_MASK 0xFFFu
#define MAT_8UC3 16u
/* MaaCore's screenshots are 1280x720 (its scale size); other sizes are read with the positions scaled. */
#define ROWS_MIN 360
#define ROWS_MAX 4320
#define COLS_MIN 640
#define COLS_MAX 7680

/* The band, at 1280x720 (measured on the Official client). The diamond: its centre, and points on the middle line of
   its outline (|dx| + |dy| = 25; the outline covers 23 to 27, about 5 px thick), the four corners and two on each edge,
   which are as far from the centre (17.7) as the axis points inside (18): a ring or a filled shape fails one of them. */
#define CENTRE_X 640
#define CENTRE_Y 665
static const signed char outline_points[][2] = {{-25, 0}, {25, 0}, {0, -25}, {0, 25}, {-12, -13}, {12, -13}, {-12, 13}, {12, 13}, {-13, -12}, {13, -12}, {-13, 12}, {13, 12}};
/* Inside the outline (|dx| + |dy| <= 18): the band shows through, dark. The second, fainter diamond grows outward from
   the outline, never inside, so nothing outside the outline is looked at near it. */
static const signed char inside_points[][2] = {{-18, 0}, {18, 0}, {0, -18}, {0, 18}, {-9, -9}, {9, -9}, {-9, 9}, {9, 9}, {0, 0}, {-8, 0}, {8, 0}, {0, -8}, {0, 8}};
/* The band beside the diamond, below the text (which is 655 to 678 and other clients' may be longer) and clear of the
   growing diamond. */
static const short band_points[][2] = {{510, 712}, {540, 712}, {760, 712}, {860, 712}, {960, 712}, {1000, 712}};
/* Grey level (mean of the three channels) of every outline point at least this (brighter than mid grey: a full band's
   is 250 to 255, its fade comes down through 140), and its channels this close (a white outline is grey, the game's
   yellow and blue buttons are not). */
#define OUTLINE_MIN 128
#define OUTLINE_CHROMA_MAX 40
/* Every inside point this much darker than the darkest outline point: a full band 190 to 200, its fade down to about
   50; 40 keeps the fade's faintest frames out. */
#define CONTRAST_MIN 40
/* Every band point at most this (the band darkens even a white page to about 80). */
#define BAND_MAX 128

#define PAUSE_MS 250
#define LIMIT_MS 60000
#define LOG_MS 5000
/* Stop is looked at this often while waiting. */
#define STOP_SLICE_MS 50

enum setup {
    SETUP_NOT_YET,
    SETUP_BUSY,
    SETUP_ON,
    SETUP_OFF,
};

static void *original_address; /* get_image_fn, read and written atomically */
static int setup_state;        /* enum setup, read and written atomically */
static int given_up;           /* the band has lasted the limit in one go: pictures pass as they are until it is gone */
static struct {
    need_exit_fn need_exit;
    mat_destroy_fn destroy;
    long pause_ms;
    long limit_ms;
    long log_ms;
} waiting;

/* The library that called (the PLT stub jumps here, so the return address is in MaaCore), else libMaaCore.so by its
   soname; NULL when neither is loaded. A lookup through its handle finds its own definitions first, then those of its
   dependencies (OpenCV), and never this object. The caller closes it: NOLOAD took a reference, maa-cli keeps its own. */
static void *caller_library(const void *caller)
{
    Dl_info info;
    void *library = dladdr(caller, &info) != 0 && info.dli_fname != NULL && info.dli_fname[0] != '\0' ? dlopen(info.dli_fname, RTLD_LAZY | RTLD_NOLOAD) : NULL;
    return library != NULL ? library : dlopen(CORE_LIBRARY, RTLD_LAZY | RTLD_NOLOAD);
}

/* The original: MaaCore's own definition. Without it nothing can construct the picture. */
static get_image_fn original(const void *caller)
{
    void *found = __atomic_load_n(&original_address, __ATOMIC_ACQUIRE);
    if (found == NULL) {
        void *library = caller_library(caller);
        if (library != NULL) {
            found = dlsym(library, NAME_GET_IMAGE);
            dlclose(library);
        }
        if (found == NULL) {
            say_as(PREFIX, "ERROR", "MaaCore's own Controller::get_image was not found; nothing can take a screenshot");
            abort();
        }
        __atomic_store_n(&original_address, found, __ATOMIC_RELEASE);
    }
    get_image_fn function;
    memcpy(&function, &found, sizeof function); /* POSIX: a data pointer from dlsym converts to a function pointer */
    return function;
}

static bool parse_ms(const char *text, size_t length, long *value)
{
    if (length == 0 || length > 7) {
        return false;
    }
    long number = 0;
    for (size_t index = 0; index < length; ++index) {
        if (text[index] < '0' || text[index] > '9') {
            return false;
        }
        number = number * 10 + (text[index] - '0');
    }
    *value = number;
    return true;
}

/* TIMES_VARIABLE: three numbers of milliseconds, the pause at least 1. */
static bool read_times(void)
{
    waiting.pause_ms = PAUSE_MS;
    waiting.limit_ms = LIMIT_MS;
    waiting.log_ms = LOG_MS;
    const char *times = getenv(TIMES_VARIABLE);
    if (times == NULL) {
        return true;
    }
    long values[3];
    const char *cursor = times;
    for (int index = 0; index < 3; ++index) {
        const char *comma = strchr(cursor, ',');
        size_t length = comma != NULL ? (size_t)(comma - cursor) : strlen(cursor);
        if (!parse_ms(cursor, length, &values[index]) || (index < 2) != (comma != NULL)) {
            return false;
        }
        cursor += length + 1;
    }
    if (values[0] < 1) {
        return false;
    }
    waiting.pause_ms = values[0];
    waiting.limit_ms = values[1];
    waiting.log_ms = values[2];
    return true;
}

static void *symbol(void *library, const char *name)
{
    return library != NULL ? dlsym(library, name) : NULL;
}

/* Why the wait cannot be used in this process, or NULL. */
static const char *prepare(const void *caller)
{
    if (!read_times()) {
        return TIMES_VARIABLE " is not <ms>,<ms>,<ms>";
    }
    void *library = caller_library(caller);
    void *need_exit = symbol(library, NAME_NEED_EXIT);
    void *destroy = symbol(library, NAME_MAT_DESTROY);
    void *major = symbol(library, NAME_CV_MAJOR);
    if (library != NULL) {
        dlclose(library);
    }
    if (need_exit == NULL) {
        return CORE_LIBRARY " has no InstHelper::need_exit (MaaCore changed)";
    }
    if (destroy == NULL || major == NULL) {
        return "the OpenCV MaaCore loads has no cv::Mat::~Mat or cv::getVersionMajor";
    }
    cv_major_fn version;
    memcpy(&version, &major, sizeof version);
    if (version() != 4) {
        return "the OpenCV MaaCore loads is not version 4, whose cv::Mat this reads";
    }
    memcpy(&waiting.need_exit, &need_exit, sizeof waiting.need_exit);
    memcpy(&waiting.destroy, &destroy, sizeof waiting.destroy);
    return NULL;
}

static void turn_off(const char *why)
{
    __atomic_store_n(&setup_state, SETUP_OFF, __ATOMIC_RELEASE);
    say_as(PREFIX, "WARN", "off: %s; MaaCore gets every screenshot as it is", why);
}

/* Whether the wait is on in this process: the variable is 1 and the functions and OpenCV are as expected. Set up by the
   first caller; a call that comes while another thread sets up passes its picture as it is. */
static bool wait_on(const void *caller)
{
    int state = __atomic_load_n(&setup_state, __ATOMIC_ACQUIRE);
    if (state == SETUP_ON || state == SETUP_OFF || state == SETUP_BUSY) {
        return state == SETUP_ON;
    }
    int expected = SETUP_NOT_YET;
    if (!__atomic_compare_exchange_n(&setup_state, &expected, SETUP_BUSY, false, __ATOMIC_ACQ_REL, __ATOMIC_ACQUIRE)) {
        return expected == SETUP_ON;
    }
    const char *value = getenv(WAIT_VARIABLE);
    if (value == NULL || strcmp(value, "1") != 0) {
        __atomic_store_n(&setup_state, SETUP_OFF, __ATOMIC_RELEASE);
        return false;
    }
    const char *why = prepare(caller);
    if (why != NULL) {
        turn_off(why);
        return false;
    }
    __atomic_store_n(&setup_state, SETUP_ON, __ATOMIC_RELEASE);
    return true;
}

/* The picture ---------------------------------------------------------------------------------------------------- */

struct picture {
    const unsigned char *data;
    size_t step;
    int rows;
    int cols;
};

enum reading {
    READ_OK,
    READ_OTHER,  /* not a picture this reads (empty, another type or size): not the band */
    READ_LAYOUT, /* not OpenCV 4's cv::Mat: the wait is turned off */
};

static enum reading read_picture(const void *mat, struct picture *picture)
{
    const unsigned char *bytes = mat;
    unsigned int flags;
    int dims;
    const unsigned char *data, *datastart, *dataend, *datalimit;
    const void *size_p, *step_p;
    size_t step[2];
    memcpy(&flags, bytes + MAT_FLAGS, sizeof flags);
    memcpy(&dims, bytes + MAT_DIMS, sizeof dims);
    memcpy(&picture->rows, bytes + MAT_ROWS, sizeof picture->rows);
    memcpy(&picture->cols, bytes + MAT_COLS, sizeof picture->cols);
    memcpy(&data, bytes + MAT_DATA, sizeof data);
    memcpy(&datastart, bytes + MAT_DATASTART, sizeof datastart);
    memcpy(&dataend, bytes + MAT_DATAEND, sizeof dataend);
    memcpy(&datalimit, bytes + MAT_DATALIMIT, sizeof datalimit);
    memcpy(&size_p, bytes + MAT_SIZE_P, sizeof size_p);
    memcpy(&step_p, bytes + MAT_STEP_P, sizeof step_p);
    memcpy(step, bytes + MAT_STEP_BUF, sizeof step);
    if ((flags & MAT_MAGIC_MASK) != MAT_MAGIC || size_p != bytes + MAT_ROWS) {
        return READ_LAYOUT;
    }
    /* More than two dimensions keep their steps elsewhere (step_p then points to an allocation). */
    if (dims != 2 || step_p != bytes + MAT_STEP_BUF || (flags & MAT_TYPE_MASK) != MAT_8UC3) {
        return READ_OTHER;
    }
    int rows = picture->rows;
    int cols = picture->cols;
    if (rows < ROWS_MIN || rows > ROWS_MAX || cols < COLS_MIN || cols > COLS_MAX || step[1] != 3 || step[0] < (size_t)cols * 3 || step[0] > (size_t)COLS_MAX * 3 * 2) {
        return READ_OTHER;
    }
    size_t used = (size_t)(rows - 1) * step[0] + (size_t)cols * 3;
    if (data == NULL || datastart == NULL || data < datastart || dataend < data || datalimit < dataend || (size_t)(dataend - data) < used) {
        return READ_OTHER;
    }
    picture->data = data;
    picture->step = step[0];
    return READ_OK;
}

/* A point given at 1280x720, scaled to the picture: its grey level (mean of the three channels) and how far apart its
   channels are. */
static int sample(const struct picture *picture, int x, int y, int *chroma)
{
    size_t column = ((size_t)x * (size_t)picture->cols + 640) / 1280;
    size_t row = ((size_t)y * (size_t)picture->rows + 360) / 720;
    const unsigned char *pixel = picture->data + row * picture->step + column * 3;
    int high = pixel[0] > pixel[1] ? pixel[0] : pixel[1];
    int low = pixel[0] < pixel[1] ? pixel[0] : pixel[1];
    high = high > pixel[2] ? high : pixel[2];
    low = low < pixel[2] ? low : pixel[2];
    *chroma = high - low;
    return (pixel[0] + pixel[1] + pixel[2]) / 3;
}

struct measure {
    int outline_min;    /* the darkest outline point */
    int outline_chroma; /* the most coloured outline point */
    int inside_max;     /* the brightest point inside */
    int band_max;       /* the brightest band point */
};

static void measure(const struct picture *picture, struct measure *found)
{
    int chroma;
    found->outline_min = 255;
    found->outline_chroma = 0;
    for (size_t index = 0; index < sizeof outline_points / sizeof outline_points[0]; ++index) {
        int grey = sample(picture, CENTRE_X + outline_points[index][0], CENTRE_Y + outline_points[index][1], &chroma);
        found->outline_min = grey < found->outline_min ? grey : found->outline_min;
        found->outline_chroma = chroma > found->outline_chroma ? chroma : found->outline_chroma;
    }
    found->inside_max = 0;
    for (size_t index = 0; index < sizeof inside_points / sizeof inside_points[0]; ++index) {
        int grey = sample(picture, CENTRE_X + inside_points[index][0], CENTRE_Y + inside_points[index][1], &chroma);
        found->inside_max = grey > found->inside_max ? grey : found->inside_max;
    }
    found->band_max = 0;
    for (size_t index = 0; index < sizeof band_points / sizeof band_points[0]; ++index) {
        int grey = sample(picture, band_points[index][0], band_points[index][1], &chroma);
        found->band_max = grey > found->band_max ? grey : found->band_max;
    }
}

static bool band_measured(const struct measure *found)
{
    return found->outline_min >= OUTLINE_MIN && found->outline_chroma <= OUTLINE_CHROMA_MAX && found->inside_max <= found->outline_min - CONTRAST_MIN && found->band_max <= BAND_MAX;
}

/* 1 the band, 0 not, -1 not OpenCV 4's cv::Mat. 31 pixels are read, nothing is allocated. */
static int band_in(const void *mat)
{
    struct picture picture;
    switch (read_picture(mat, &picture)) {
    case READ_LAYOUT:
        return -1;
    case READ_OTHER:
        return 0;
    case READ_OK:
        break;
    }
    struct measure found;
    measure(&picture, &found);
    return band_measured(&found) ? 1 : 0;
}

/* For checks without a device: 1 when the cv::Mat (OpenCV 4) shows the band, 0 when not, -1 when it is not such a Mat. */
EXPORT int maa_webui_server_wait_band(const void *mat);

int maa_webui_server_wait_band(const void *mat)
{
    return band_in(mat);
}

/* The wait --------------------------------------------------------------------------------------------------------- */

static long elapsed_ms(const struct timespec *start)
{
    struct timespec now;
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (long)(now.tv_sec - start->tv_sec) * 1000 + (now.tv_nsec - start->tv_nsec) / 1000000;
}

static void pause_ms(long milliseconds)
{
    struct timespec pause = {milliseconds / 1000, (milliseconds % 1000) * 1000000};
    while (nanosleep(&pause, &pause) != 0 && errno == EINTR) {
    }
}

/* Waits `milliseconds`, looking at Stop every STOP_SLICE_MS; false on Stop. */
static bool pause_unless_stopped(const void *controller, long milliseconds)
{
    while (milliseconds > 0) {
        if (waiting.need_exit(controller)) {
            return false;
        }
        long slice = milliseconds < STOP_SLICE_MS ? milliseconds : STOP_SLICE_MS;
        pause_ms(slice);
        milliseconds -= slice;
    }
    return !waiting.need_exit(controller);
}

/* Whether the picture in the slot shows the band; a picture that is not OpenCV 4's cv::Mat turns the wait off. */
static bool band_shown(const void *slot)
{
    int band = band_in(slot);
    if (band < 0) {
        turn_off("a screenshot is not laid out as OpenCV 4's cv::Mat");
        return false;
    }
    return band > 0;
}

EXPORT void *hook_get_image(void *slot, void *controller, bool raw) __asm__(NAME_GET_IMAGE);

void *hook_get_image(void *slot, void *controller, bool raw)
{
    const void *caller = __builtin_return_address(0);
    get_image_fn get_image = original(caller);
    get_image(slot, controller, raw);
    if (!wait_on(caller)) {
        return slot;
    }
    if (!band_shown(slot)) {
        __atomic_store_n(&given_up, 0, __ATOMIC_RELAXED);
        return slot;
    }
    if (__atomic_load_n(&given_up, __ATOMIC_RELAXED)) {
        return slot; /* still the band that outlasted the limit: MaaCore goes on as it would without the hook */
    }
    struct timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    for (;;) {
        long waited = elapsed_ms(&start);
        if (waited >= waiting.limit_ms) {
            __atomic_store_n(&given_up, 1, __ATOMIC_RELAXED);
            say_as(PREFIX, "WARN", "the game has waited for its server for %ld s; MaaCore gets the screenshots as they are until that ends", (waited + 500) / 1000);
            return slot;
        }
        long pause = waiting.limit_ms - waited < waiting.pause_ms ? waiting.limit_ms - waited : waiting.pause_ms;
        if (!pause_unless_stopped(controller, pause)) {
            return slot; /* Stop: MaaCore ends the task as soon as it looks */
        }
        waiting.destroy(slot);
        get_image(slot, controller, raw);
        if (!band_shown(slot)) {
            waited = elapsed_ms(&start);
            if (waited >= waiting.log_ms) {
                say_as(PREFIX, "INFO", "waited %ld s for the game's server", (waited + 500) / 1000);
            }
            return slot;
        }
    }
}

#else

/* Not x86-64: get_image stays MaaCore's own (see above). ISO C wants a declaration in every file. */
typedef int server_wait_not_built;

#endif
