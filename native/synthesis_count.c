/*
 * 合成数量 (number to craft) for 缺口材料合成 (MiniGame@MaterialSynthesis): a preloaded hook for MaaCore
 * (DESIGN section 7.1).
 *
 * MaaCore's material synthesis plugin crafts what the game says is missing. With MAA_WEBUI_SYNTHESIS_COUNT set to
 * N (1 to 999) and this object in LD_PRELOAD, it crafts N units of the opened material instead, one unit per press
 * of 加工, for as long as the ingredients and the workshop operators allow. Without the variable, or with any other
 * value, every hook only calls MaaCore's own function.
 *
 * libMaaCore.so exports the plugin's member functions and calls them through its PLT, so the definitions below
 * (same mangled names) take their place; the originals are looked up in libMaaCore.so itself. While N is set, the
 * game's missing number (需加工) and its 已满足 badge are ignored at every depth:
 *   - read_number(RequiredCount): 1, so every press of 加工 makes exactly one unit (craft_batch).
 *   - run_task(Satisfied): at depth 0 true once N units are crafted; deeper, true once this recipe has made its
 *     one unit. Entering an ingredient's recipe therefore crafts one unit of it and returns to the parent.
 *   - run_task(Ingredient1Available), the first ingredient request of a loop round, at every depth: the hook gets
 *     the ingredients ready itself (prepare_ingredients). It looks at the three labels for a grey 去查看 (the run
 *     ends, on_grey_ingredient), else enters the first yellow 可加工 one and crafts one unit of it one level down,
 *     and again until no label is yellow. The round's six ingredient requests then answer false, so the plugin goes
 *     on to the operator and 加工. (The plugin itself looks at each ingredient once per round, so a recipe that
 *     needs 4 of something with 2 in stock would not be covered by one unit.)
 *   - run_task(Start): the original, counted when it went through; refused when it would make more than asked or
 *     when the operator slot is empty (start_craft: never a unit without an operator or with 超负荷加工).
 *   - run_task(Increase): refused, every batch is one unit.
 *   - run_task(HasParent): the original; when the return arrow is not found, the run ends with that reason.
 *   - synthesize_material: keeps the depth and the arguments for the nested calls; depth 0 starts a new count and
 *     lends its operation budget, which every unit of the opened material refills, so a long run is not cut off
 *     while a loop without progress still ends. A run that the hook ends passes its reason up the plugin's own
 *     path: the next ingredient request answers true without clicking, and the plugin's nested call returns the
 *     reason, so report_result gets the true one (no operator, navigation, ...), not "insufficient".
 *   - report_result: logs why the run ended, then the original.
 * Stop (need_exit) makes every original run_task return true without acting; the hook never loops on that, and
 * prints its stop reasons only from report_result, which MaaCore does not call for a cancelled run.
 *
 * Progress goes to stderr in maa-cli's log format, `[YYYY-MM-DD HH:MM:SS LEVEL] message`.
 *
 * Written against MaaCore v6.23.4 (clang, libc++). The web UI refuses the option when the installed
 * libMaaCore.so lacks one of the four names below; a changed signature under the same name is not detected.
 *
 * Build: cc -shared -fPIC -O2 -Wall -Wextra -o synthesis_count.so synthesis_count.c -ldl
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#if !defined(__x86_64__) && !defined(__aarch64__)
#error "written for the x86-64 and AArch64 Linux builds of MaaCore"
#endif

#define EXPORT __attribute__((visibility("default")))

#define COUNT_VARIABLE "MAA_WEBUI_SYNTHESIS_COUNT"
#define COUNT_MAX 999
#define CORE_LIBRARY "libMaaCore.so"
/* Units of one ingredient crafted for one unit of its parent before the hook gives up: recipes need single-digit
   amounts, so an ingredient still short after this many is not getting closer. */
#define INGREDIENT_CRAFTS_MAX 9

/* asst::MaterialSynthesisTaskPlugin members. The web UI's compatibility check looks for the same four names
   (maa_webui/synthesis.py, REQUIRED_SYMBOLS). */
#define NAME_SYNTHESIZE "_ZN4asst27MaterialSynthesisTaskPlugin19synthesize_materialEiRNSt3__113unordered_setINS1_12basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEENS1_4hashIS8_EENS1_8equal_toIS8_EENS6_IS8_EEEERiRNS_21InfrastProcessingTaskERb"
#define NAME_READ_NUMBER "_ZN4asst27MaterialSynthesisTaskPlugin11read_numberERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE"
#define NAME_RUN_TASK "_ZN4asst27MaterialSynthesisTaskPlugin8run_taskERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEEi"
#define NAME_REPORT_RESULT "_ZN4asst27MaterialSynthesisTaskPlugin13report_resultENS0_6ResultE"

/* MaterialSynthesisTaskPlugin::Result, in declaration order. */
enum result {
    RESULT_COMPLETED,
    RESULT_INSUFFICIENT_RESOURCES,
    RESULT_OPERATOR_UNAVAILABLE,
    RESULT_UNSUPPORTED,
    RESULT_NAVIGATION_FAILED,
    RESULT_CANCELLED,
};

/* std::optional<int> (libc++) is trivially copyable and 8 bytes, so it comes back in one register: the value in
   bytes 0 to 3, the engaged flag in byte 4. */
struct optional_int {
    int32_t value;
    uint8_t engaged;
    uint8_t padding[3];
};
_Static_assert(sizeof(struct optional_int) == 8, "std::optional<int> is 8 bytes");

/* Reading std::string (libc++, std::__1, default layout, 64-bit little-endian), 24 bytes. Bit 0 of the first byte
   tells the two forms apart:
     long form  (bit 0 set):   size_t capacity_and_flag; size_t size; char *data;
                               the first word is the allocated size with bit 0 set (sizes are even)
     short form (bit 0 clear): unsigned char size_and_flag; char data[23];
                               size = first byte >> 1, at most 22, the text follows at offset 1
   A string uses the short form whenever its text fits, except after reserve() or shrinking, which can leave a short
   text in the long form; so the flag is read, never guessed from the length. */
struct text {
    const char *data;
    size_t size;
};

struct libcxx_string {
    unsigned char bytes[24];
};
_Static_assert(sizeof(struct libcxx_string) == 3 * sizeof(size_t), "std::string is three words");

static struct text string_text(const void *string)
{
    const unsigned char *bytes = string;
    struct text text;
    if (bytes[0] & 1u) {
        memcpy(&text.size, bytes + sizeof(size_t), sizeof text.size);
        memcpy(&text.data, bytes + 2 * sizeof(size_t), sizeof text.data);
    } else {
        text.size = bytes[0] >> 1;
        text.data = (const char *)bytes + 1;
    }
    return text;
}

/* A long-form std::string over a static text, for names this hook passes to MaaCore (taken as const&, so it is
   only read, never freed). */
static void make_long_string(struct libcxx_string *string, const char *data)
{
    size_t size = strlen(data);
    size_t allocated = ((size + 1) + 15) & ~(size_t)15;
    size_t first = allocated | 1u;
    memcpy(string->bytes, &first, sizeof first);
    memcpy(string->bytes + sizeof(size_t), &size, sizeof size);
    memcpy(string->bytes + 2 * sizeof(size_t), &data, sizeof data);
}

/* Task names ------------------------------------------------------------------------------------------------ */

#define TASK_PREFIX "MiniGame@MaterialSynthesis@"

enum task {
    TASK_OTHER,
    TASK_REQUIRED_COUNT,
    TASK_SATISFIED,
    TASK_START,
    TASK_INCREASE,
    TASK_HAS_PARENT,
    TASK_INGREDIENT_AVAILABLE,
    TASK_INGREDIENT_UNAVAILABLE,
};

static const char *const available_names[] = {TASK_PREFIX "Ingredient1Available", TASK_PREFIX "Ingredient2Available", TASK_PREFIX "Ingredient3Available"};
static const char *const unavailable_names[] = {TASK_PREFIX "Ingredient1Unavailable", TASK_PREFIX "Ingredient2Unavailable", TASK_PREFIX "Ingredient3Unavailable"};

static bool text_is(struct text text, const char *name)
{
    size_t size = strlen(name);
    return text.size == size && memcmp(text.data, name, size) == 0;
}

/* The task a name stands for; `ingredient` gets 1 to 3 for the ingredient tasks. */
static enum task classify(const void *name, int *ingredient)
{
    struct text text = string_text(name);
    if (text.size <= sizeof TASK_PREFIX - 1 || memcmp(text.data, TASK_PREFIX, sizeof TASK_PREFIX - 1) != 0) {
        return TASK_OTHER;
    }
    if (text_is(text, TASK_PREFIX "RequiredCount")) {
        return TASK_REQUIRED_COUNT;
    }
    if (text_is(text, TASK_PREFIX "Satisfied")) {
        return TASK_SATISFIED;
    }
    if (text_is(text, TASK_PREFIX "Start")) {
        return TASK_START;
    }
    if (text_is(text, TASK_PREFIX "Increase")) {
        return TASK_INCREASE;
    }
    if (text_is(text, TASK_PREFIX "HasParent")) {
        return TASK_HAS_PARENT;
    }
    for (int index = 0; index < 3; ++index) {
        if (text_is(text, available_names[index])) {
            *ingredient = index + 1;
            return TASK_INGREDIENT_AVAILABLE;
        }
        if (text_is(text, unavailable_names[index])) {
            *ingredient = index + 1;
            return TASK_INGREDIENT_UNAVAILABLE;
        }
    }
    return TASK_OTHER;
}

/* Where the ingredient labels sit on the page (the ROIs of IngredientKAvailable / IngredientKUnavailable). */
static const char *position_name(int ingredient)
{
    switch (ingredient) {
    case 1:
        return "top";
    case 2:
        return "lower left";
    case 3:
        return "lower right";
    default:
        return "?";
    }
}

/* Log lines ------------------------------------------------------------------------------------------------- */

__attribute__((format(printf, 2, 3))) static void say(const char *level, const char *format, ...)
{
    char line[600];
    time_t now = time(NULL);
    struct tm local;
    size_t used = 0;
    if (localtime_r(&now, &local) != NULL) {
        used = strftime(line, sizeof line, "[%Y-%m-%d %H:%M:%S ", &local);
    }
    if (used == 0) {
        used = (size_t)snprintf(line, sizeof line, "[0000-00-00 00:00:00 ");
    }
    int written = snprintf(line + used, sizeof line - used, "%-5s] synthesis count: ", level);
    if (written > 0 && (size_t)written < sizeof line - used) {
        used += (size_t)written;
        va_list args;
        va_start(args, format);
        written = vsnprintf(line + used, sizeof line - used, format, args);
        va_end(args);
        used = written < 0 ? used : used + (size_t)written;
    }
    if (used > sizeof line - 2) {
        used = sizeof line - 2;
    }
    line[used++] = '\n';
    /* One write per line, so the line is not split by MaaCore's own output. */
    if (write(STDERR_FILENO, line, used) < 0) {
        /* stderr is gone; nothing else to do */
    }
}

static void depth_text(char *buffer, size_t size, int depth)
{
    if (depth == 0) {
        snprintf(buffer, size, "depth 0 (the opened material)");
    } else {
        snprintf(buffer, size, "depth %d (%d level%s below the opened material)", depth, depth, depth == 1 ? "" : "s");
    }
}

/* The originals ----------------------------------------------------------------------------------------------- */

typedef int (*synthesize_fn)(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized);
typedef struct optional_int (*read_number_fn)(void *self, const void *task_name);
typedef bool (*run_task_fn)(void *self, const void *task_name, int retry_times);
typedef void (*report_result_fn)(void *self, int result);

static struct {
    bool tried;
    bool ok;
    synthesize_fn synthesize;
    read_number_fn read_number;
    run_task_fn run_task;
    report_result_fn report_result;
} core;

/* Looks the originals up in the already loaded libMaaCore.so (by its soname). maa-cli loads it RTLD_LOCAL, so
   RTLD_NEXT would not find them; a lookup through its own handle does, and does not see this object. */
static bool resolve(void)
{
    if (core.tried) {
        return core.ok;
    }
    core.tried = true;
    void *library = dlopen(CORE_LIBRARY, RTLD_LAZY | RTLD_NOLOAD);
    if (library == NULL) {
        say("ERROR", "%s is not loaded; the hook stops the synthesis without crafting", CORE_LIBRARY);
        return false;
    }
    void *synthesize = dlsym(library, NAME_SYNTHESIZE);
    void *read_number = dlsym(library, NAME_READ_NUMBER);
    void *run_task = dlsym(library, NAME_RUN_TASK);
    void *report_result = dlsym(library, NAME_REPORT_RESULT);
    dlclose(library); /* NOLOAD took a reference; maa-cli keeps its own */
    if (synthesize == NULL || read_number == NULL || run_task == NULL || report_result == NULL) {
        say("ERROR", "%s lacks a function this hook replaces (MaaCore changed); the hook stops the synthesis without crafting", CORE_LIBRARY);
        return false;
    }
    /* POSIX: a data pointer from dlsym converts to a function pointer. */
    memcpy(&core.synthesize, &synthesize, sizeof synthesize);
    memcpy(&core.read_number, &read_number, sizeof read_number);
    memcpy(&core.run_task, &run_task, sizeof run_task);
    memcpy(&core.report_result, &report_result, sizeof report_result);
    core.ok = true;
    return true;
}

/* For checks without a device: 1 when the four originals resolve from inside this object. */
EXPORT int maa_webui_synthesis_count_resolve(void);

int maa_webui_synthesis_count_resolve(void)
{
    return resolve() ? 1 : 0;
}

/* The count --------------------------------------------------------------------------------------------------- */

/* N from MAA_WEBUI_SYNTHESIS_COUNT: digits only, 1 to COUNT_MAX. 0 means off (unset, empty or anything else). */
static int parse_count(const char *value, bool *invalid)
{
    *invalid = false;
    if (value == NULL || value[0] == '\0') {
        return 0;
    }
    long number = 0;
    for (const char *cursor = value; *cursor != '\0'; ++cursor) {
        if (*cursor < '0' || *cursor > '9' || number > COUNT_MAX) {
            *invalid = true;
            return 0;
        }
        number = number * 10 + (*cursor - '0');
    }
    if (number < 1 || number > COUNT_MAX) {
        *invalid = true;
        return 0;
    }
    return (int)number;
}

static struct {
    bool read;
    bool invalid;
    bool warned;
    int target;
} setting;

static int target_count(void)
{
    if (!setting.read) {
        setting.read = true;
        setting.target = parse_count(getenv(COUNT_VARIABLE), &setting.invalid);
    }
    return setting.target;
}

/* One call of synthesize_material: its arguments (for the nested calls the hook makes) and what it has done. */
struct frame {
    struct frame *outer;
    void *self;
    int depth;
    void *material_stack;
    int *operation_budget;
    void *processing_task;
    bool *operator_selection_initialized;
    int position;   /* the parent's ingredient this recipe was entered from (1 to 3), 0 when not known */
    int made;       /* units this call crafted */
    bool answered;  /* this loop round's ingredients are ready; its ingredient requests answer false */
};

/* Why the hook ended a run (printed by report_result). */
enum stop_reason {
    STOP_NONE,
    STOP_RESULT,      /* a nested call ended with a result other than Completed */
    STOP_GREY,        /* a short ingredient is labelled 去查看 */
    STOP_NO_PROGRESS, /* an ingredient stayed short after INGREDIENT_CRAFTS_MAX units of it */
    STOP_NO_PARENT,   /* the return arrow to the parent recipe was not found */
    STOP_REFUSED,     /* MaaCore asked for a step that would make more than one unit */
    STOP_EMPTY_SLOT,  /* the workshop operator slot was empty right before 加工 */
};

/* One run of the plugin, from depth 0 starting to report_result. The plugin runs on one MaaCore task thread, so
   plain statics do. */
static struct {
    bool started;
    struct frame *frame;     /* innermost synthesize_material call, NULL outside */
    int crafted;             /* units of the opened material crafted in this run */
    int batch;               /* units the depth-0 craft being prepared makes, 0 when none is prepared */
    int *budget;             /* the plugin's operation budget while depth 0 runs */
    int budget_full;         /* its value when depth 0 started */
    int budget_left;         /* its value when depth 0 returned */
    int entering;            /* ingredient position of the nested call being made */
    enum stop_reason stop;   /* set: the run ends, and stop_result is what the plugin's nested calls return */
    int stop_result;
    int stop_depth;
    int stop_position;
    char stop_detail[200];
} run;

static bool active(void)
{
    return target_count() > 0 && run.frame != NULL;
}

/* Ends the run with `result`; the first reason is kept. Printed by report_result, so a cancelled run, on which
   every original run_task answers true, prints nothing misleading. */
static void stop_run(enum stop_reason reason, int result, int position, const char *detail)
{
    if (run.stop != STOP_NONE) {
        return;
    }
    run.stop = reason;
    run.stop_result = result;
    run.stop_depth = run.frame != NULL ? run.frame->depth : 0;
    run.stop_position = position;
    snprintf(run.stop_detail, sizeof run.stop_detail, "%s", detail != NULL ? detail : "");
}

/* How many units one press of 加工 makes: always 1. The plugin presses + (number - 1) times and takes every press
   as done, but + does nothing (a 材料不足 toast) when the ingredients do not cover one more, so only a batch of one
   is counted exactly. Batching would change this function and should then read the selected number back. */
static int craft_batch(int remaining)
{
    return remaining > 0 ? 1 : 0;
}

/* What to do with a short ingredient that the game labels 去查看 instead of 可加工. Today: end the run, before
   anything more is entered or crafted at this depth. The label also carries an arrow and may open that
   ingredient's recipe; entering it instead would be decided here, and is not implemented. */
enum grey_action {
    GREY_END_RUN,
};

static enum grey_action on_grey_ingredient(int depth, int ingredient)
{
    (void)depth;
    (void)ingredient;
    return GREY_END_RUN;
}

static struct libcxx_string available_strings[3];
static struct libcxx_string unavailable_strings[3];
static struct libcxx_string no_operator_string;

static void make_strings(void)
{
    static bool made;
    if (!made) {
        for (int index = 0; index < 3; ++index) {
            make_long_string(&available_strings[index], available_names[index]);
            make_long_string(&unavailable_strings[index], unavailable_names[index]);
        }
        make_long_string(&no_operator_string, TASK_PREFIX "NoOperator");
        made = true;
    }
}

EXPORT int hook_synthesize_material(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized) __asm__(NAME_SYNTHESIZE);

/* Gets the ingredients of the current recipe ready for one unit, before the plugin presses 加工: a grey label ends
   the run; each yellow one is entered and one unit of it crafted one level down, until none is yellow. Returns
   false when they are ready, true when the run ends (the plugin then makes its nested call, which returns the
   reason). Every original call here is a single look (retry 0); after Stop they all answer true, and the nested
   call returns Cancelled at once, so this never loops on a stopped run. */
static bool prepare_ingredients(struct frame *frame)
{
    int crafted[3] = {0, 0, 0};
    make_strings();
    for (;;) {
        for (int index = 0; index < 3; ++index) {
            if (core.run_task(frame->self, &unavailable_strings[index], 0)) {
                switch (on_grey_ingredient(frame->depth, index + 1)) {
                case GREY_END_RUN:
                    stop_run(STOP_GREY, RESULT_INSUFFICIENT_RESOURCES, index + 1, NULL);
                    return true;
                }
            }
        }
        int entered = 0;
        for (int index = 0; index < 3 && entered == 0; ++index) {
            if (core.run_task(frame->self, &available_strings[index], 0)) {
                entered = index + 1; /* the label was tapped: the page is now that ingredient's recipe */
            }
        }
        if (entered == 0) {
            frame->answered = true;
            return false;
        }
        if (crafted[entered - 1] >= INGREDIENT_CRAFTS_MAX) {
            char detail[120];
            snprintf(detail, sizeof detail, "still short after %d units of it were crafted for one unit of its parent", INGREDIENT_CRAFTS_MAX);
            stop_run(STOP_NO_PROGRESS, RESULT_INSUFFICIENT_RESOURCES, entered, detail);
            return true;
        }
        ++crafted[entered - 1];
        run.entering = entered;
        int result = hook_synthesize_material(frame->self, frame->depth + 1, frame->material_stack, frame->operation_budget, frame->processing_task, frame->operator_selection_initialized);
        if (result != RESULT_COMPLETED) {
            stop_run(STOP_RESULT, result, entered, NULL);
            return true;
        }
    }
}

/* 加工: one unit, counted when MaaCore saw it through (the obtained-items screen and back to the workshop page).
   At depth 0 never more than N in all, and each unit refills the operation budget; deeper, one unit per call.
   Never with an empty operator slot or with 超负荷加工 showing, at any depth: the plugin's last step before this
   is always a LowMood check (six looks when negative) taken after any change of operator, and a unit is one, so
   超负荷加工 is covered. Its only empty-slot look is a single one at the start of the operator step; when that
   misses and no full-morale operator can be picked, it keeps "the current operator", which is none. So one more
   look here (one screenshot; its tap on a match opens the operator list, and the run ends there). */
static bool start_craft(struct frame *frame, const void *name, int retry_times)
{
    int target = target_count();
    if (frame->depth == 0 ? run.batch <= 0 || run.crafted + run.batch > target : frame->made > 0) {
        say("ERROR", "refused to press 加工 at depth %d: more than one unit or more than %d in all (MaaCore changed?)", frame->depth, target);
        stop_run(STOP_REFUSED, RESULT_NAVIGATION_FAILED, 0, NULL);
        return false;
    }
    make_strings();
    if (core.run_task(frame->self, &no_operator_string, 0)) {
        stop_run(STOP_EMPTY_SLOT, RESULT_OPERATOR_UNAVAILABLE, 0, NULL);
        return false;
    }
    bool done = core.run_task(frame->self, name, retry_times);
    if (!done) {
        run.batch = 0;
        return false;
    }
    if (frame->depth == 0) {
        run.crafted += run.batch;
        run.batch = 0;
        if (run.budget != NULL) {
            *run.budget = run.budget_full;
        }
        say("INFO", "crafted %d/%d", run.crafted, target);
    } else {
        ++frame->made;
        if (frame->position > 0) {
            say("INFO", "crafted 1 of the %s ingredient (depth %d)", position_name(frame->position), frame->depth);
        } else {
            say("INFO", "crafted 1 ingredient (depth %d)", frame->depth);
        }
    }
    return true;
}

/* The hooks ----------------------------------------------------------------------------------------------------- */

EXPORT struct optional_int hook_read_number(void *self, const void *task_name) __asm__(NAME_READ_NUMBER);
EXPORT bool hook_run_task(void *self, const void *task_name, int retry_times) __asm__(NAME_RUN_TASK);
EXPORT void hook_report_result(void *self, int result) __asm__(NAME_REPORT_RESULT);

int hook_synthesize_material(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    if (!resolve()) {
        return RESULT_UNSUPPORTED;
    }
    int target = target_count();
    if (target <= 0) {
        if (depth == 0 && setting.invalid && !setting.warned) {
            setting.warned = true;
            say("WARN", "%s is not a whole number from 1 to %d; crafting only what the game says is missing", COUNT_VARIABLE, COUNT_MAX);
        }
        return core.synthesize(self, depth, material_stack, operation_budget, processing_task, operator_selection_initialized);
    }
    if (depth == 0) {
        memset(&run, 0, sizeof run);
        run.started = true;
        run.budget = operation_budget;
        run.budget_full = operation_budget != NULL ? *operation_budget : 0;
        say("INFO", "crafting %d of the opened material, one unit at a time", target);
    } else if (run.stop != STOP_NONE) {
        return run.stop_result; /* the plugin passes the reason up (see prepare_ingredients) */
    }
    struct frame frame = {
        .outer = run.frame,
        .self = self,
        .depth = depth,
        .material_stack = material_stack,
        .operation_budget = operation_budget,
        .processing_task = processing_task,
        .operator_selection_initialized = operator_selection_initialized,
        .position = run.entering,
    };
    run.entering = 0;
    run.frame = &frame;
    int result = core.synthesize(self, depth, material_stack, operation_budget, processing_task, operator_selection_initialized);
    run.frame = frame.outer;
    if (run.stop != STOP_NONE && result != RESULT_CANCELLED) {
        result = run.stop_result; /* e.g. a refused 加工 comes back as NavigationFailed */
    }
    if (depth == 0) {
        run.budget_left = operation_budget != NULL ? *operation_budget : 0;
        run.budget = NULL;
        if (result == RESULT_CANCELLED) {
            say("WARN", "cancelled after %d/%d", run.crafted, target); /* report_result is not called then */
        }
    }
    return result;
}

struct optional_int hook_read_number(void *self, const void *task_name)
{
    struct optional_int none = {0, 0, {0, 0, 0}};
    if (!resolve()) {
        return none;
    }
    int ingredient = 0;
    if (active() && classify(task_name, &ingredient) == TASK_REQUIRED_COUNT) {
        /* The game's number is not read: N counts whatever it says, also when it shows none or 已满足. */
        int batch = craft_batch(run.frame->depth == 0 ? target_count() - run.crafted : 1 - run.frame->made);
        if (run.frame->depth == 0) {
            run.batch = batch;
        }
        if (batch <= 0) {
            return none; /* the plugin stops (Unsupported) without crafting */
        }
        struct optional_int number = {batch, 1, {0, 0, 0}};
        return number;
    }
    return core.read_number(self, task_name);
}

bool hook_run_task(void *self, const void *task_name, int retry_times)
{
    if (!resolve()) {
        return false;
    }
    if (!active()) {
        return core.run_task(self, task_name, retry_times);
    }
    struct frame *frame = run.frame;
    int ingredient = 0;
    switch (classify(task_name, &ingredient)) {
    case TASK_SATISFIED:
        if (run.stop != STOP_NONE) {
            return false;
        }
        return frame->depth == 0 ? run.crafted >= target_count() : frame->made > 0;
    case TASK_INGREDIENT_AVAILABLE:
        if (run.stop != STOP_NONE) {
            return true; /* no tap: the plugin's nested call returns the reason */
        }
        if (ingredient == 1) {
            frame->answered = false;
            return prepare_ingredients(frame);
        }
        if (frame->answered) {
            return false;
        }
        break; /* not after Ingredient1Available (MaaCore changed?): the plugin enters it itself */
    case TASK_INGREDIENT_UNAVAILABLE:
        if (run.stop != STOP_NONE) {
            return true;
        }
        if (frame->answered) {
            return false;
        }
        break;
    case TASK_INCREASE:
        if (run.stop == STOP_NONE) {
            say("ERROR", "refused to press + at depth %d: every batch is one unit (MaaCore changed?)", frame->depth);
            stop_run(STOP_REFUSED, RESULT_NAVIGATION_FAILED, 0, NULL);
        }
        return false;
    case TASK_START:
        if (run.stop != STOP_NONE) {
            return false;
        }
        return start_craft(frame, task_name, retry_times);
    case TASK_HAS_PARENT:
        if (run.stop == STOP_NONE && frame->depth > 0 && !core.run_task(self, task_name, retry_times)) {
            stop_run(STOP_NO_PARENT, RESULT_NAVIGATION_FAILED, frame->position, NULL);
            return false;
        }
        return true;
    case TASK_REQUIRED_COUNT:
    case TASK_OTHER:
        break;
    }
    return core.run_task(self, task_name, retry_times);
}

static void say_stop_detail(void)
{
    char where[96];
    depth_text(where, sizeof where, run.stop_depth);
    const char *position = position_name(run.stop_position);
    switch (run.stop) {
    case STOP_GREY:
        say("WARN", "%s: the %s ingredient is short and the game offers 去查看 (View) for it, not 可加工 (Craftable); stopped without crafting more at this depth", where, position);
        break;
    case STOP_NO_PROGRESS:
        say("WARN", "%s: the %s ingredient is %s", where, position, run.stop_detail);
        break;
    case STOP_NO_PARENT:
        say("WARN", "%s: could not return to the parent recipe (no return arrow found) after crafting the %s ingredient", where, position);
        break;
    case STOP_EMPTY_SLOT:
        say("WARN", "%s: the workshop operator slot was empty right before 加工; nothing is crafted without an operator", where);
        break;
    case STOP_NONE:
    case STOP_RESULT:
    case STOP_REFUSED:
        break;
    }
}

void hook_report_result(void *self, int result)
{
    if (!resolve()) {
        return;
    }
    int target = target_count();
    if (target > 0) {
        int crafted = run.started ? run.crafted : 0;
        say_stop_detail();
        if (run.stop == STOP_GREY) {
            say("WARN", "stopped after %d/%d: an ingredient is short and the game does not offer to craft it", crafted, target);
        } else if (run.stop == STOP_NO_PROGRESS) {
            say("WARN", "stopped after %d/%d: an ingredient stayed short", crafted, target);
        } else if (run.stop == STOP_NO_PARENT) {
            say("WARN", "stopped after %d/%d: could not return to the parent recipe", crafted, target);
        } else if (run.stop == STOP_EMPTY_SLOT) {
            say("WARN", "stopped after %d/%d: no workshop operator with full morale is left (the slot is empty)", crafted, target);
        } else if (run.stop == STOP_REFUSED) {
            say("WARN", "stopped after %d/%d: refused a step that would craft more than asked", crafted, target);
        } else {
            switch (result) {
            case RESULT_COMPLETED:
                say("INFO", "done: crafted %d/%d", crafted, target);
                break;
            case RESULT_INSUFFICIENT_RESOURCES:
                if (run.started && run.budget_left <= 0) {
                    say("WARN", "stopped after %d/%d: operation limit (%d steps without finishing a unit of the opened material)", crafted, target, run.budget_full);
                } else {
                    say("WARN", "stopped after %d/%d: insufficient ingredients or a processing limit (recipe depth or a recipe cycle)", crafted, target);
                }
                break;
            case RESULT_OPERATOR_UNAVAILABLE:
                say("WARN", "stopped after %d/%d: no workshop operator with full morale is left", crafted, target);
                break;
            case RESULT_UNSUPPORTED:
                say("WARN", "stopped after %d/%d: unsupported (material or page not recognised)", crafted, target);
                break;
            case RESULT_NAVIGATION_FAILED:
                say("WARN", "stopped after %d/%d: the workshop page was not recognised", crafted, target);
                break;
            case RESULT_CANCELLED:
                say("WARN", "cancelled after %d/%d", crafted, target);
                break;
            default:
                say("WARN", "stopped after %d/%d: result %d", crafted, target, result);
                break;
            }
        }
        memset(&run, 0, sizeof run);
    }
    core.report_result(self, result);
}
