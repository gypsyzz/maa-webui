/*
 * 合成数量 (number to craft) for 缺口材料合成 (MiniGame@MaterialSynthesis): a preloaded hook for MaaCore
 * (DESIGN section 7.1). With stock_craft.c it is one shared object, which also does 库存合成 (DESIGN 7.2).
 *
 * MaaCore's material synthesis plugin crafts what the game says is missing. With MAA_WEBUI_SYNTHESIS_COUNT set to
 * N (1 to 999) and this object in LD_PRELOAD, it crafts N units of the opened material instead, for as long as the
 * ingredients and the workshop operators allow: in batches whose size it reads back from the page when the web
 * UI's task file is loaded (MAA_WEBUI_SYNTHESIS_READINGS, native/synthesis_tasks.json), else one unit per press of
 * 加工. Without the count variable, or with any other value, every hook only calls MaaCore's own function (unless a
 * plugin run belongs to 库存合成, see stock_craft.c).
 *
 * libMaaCore.so exports the plugin's member functions and calls them through its PLT (verify through the plugin's
 * vtable, whose entry is a symbolic relocation), so the definitions below (same mangled names) take their place; the
 * originals are looked up in libMaaCore.so itself. While N is set, the game's missing number (需加工) and its 已满足
 * badge are ignored at every depth:
 *   - read_number(RequiredCount): 1, so the plugin's own steps (operator choice, overload check) always deal with
 *     one unit (craft_batch); a batch is made only in the hook's last step before 加工 (raise_count).
 *   - run_task(Satisfied): at depth 0 true once N units are crafted; deeper, true once this recipe has made one
 *     batch. Entering an ingredient's recipe therefore crafts one batch of it and returns to the parent.
 *   - run_task(Ingredient1Available), the first ingredient request of a loop round, at every depth: the hook gets
 *     the ingredients ready itself (prepare_ingredients). It looks at the three labels for a grey 去查看 (the run
 *     ends, on_grey_ingredient), else enters the first yellow 可加工 one and crafts one batch of it one level down,
 *     and again until no label is yellow. The round's six ingredient requests then answer false, so the plugin goes
 *     on to the operator and 加工. (The plugin itself looks at each ingredient once per round, so a recipe that
 *     needs 4 of something with 2 in stock would not be covered by one unit.)
 *   - run_task(LowMood): the plugin's look before it chooses an operator takes 2 looks (a miss is caught by the
 *     last one); its last look before 加工 takes 2 only when the page reads morale left >= the cost of the unit,
 *     else its own 6 (final_mood_check).
 *   - run_task(Start): refused when it would make more than asked or when the operator slot is empty; else, with
 *     page readings, the batch is raised (raise_count): + up to k - 1 times, k = min(units still wanted, units the
 *     operator's morale covers), the number on the page read back and cross-checked against the morale cost (or
 *     the 龙门币 cost), 超负荷加工 checked again and the batch lowered until it is gone; then the original 加工,
 *     counted with the number read, never the number asked for. Never a unit without an operator or overloaded.
 *   - run_task(Increase): refused when the plugin asks; the hook presses + itself.
 *   - run_task(HasParent): the original; when the return arrow is not found, the run ends with that reason.
 *   - recognize_material: the original; its id is kept for the frame, so the crafted lines name the item.
 *   - synthesize_material: keeps the depth and the arguments for the nested calls; depth 0 starts a new count and
 *     lends its operation budget, which every unit of the opened material refills, so a long run is not cut off
 *     while a loop without progress still ends. A run that the hook ends passes its reason up the plugin's own
 *     path: the next ingredient request answers true without clicking, and the plugin's nested call returns the
 *     reason, so report_result gets the true one (no operator, navigation, ...), not "insufficient".
 *   - report_result: logs why the run ended, then the original.
 *   - verify: the original; each true answer is one Custom run of the plugin's entry task, counted for 库存合成.
 *   - InfrastAbstractTask::read_facility_number (optional): the original, and while a craft of ours is under way a
 *     reading that is no room of the base (is_room) comes back empty. MaaCore reads the label area above each operator
 *     card of the list and skips the operator as stationed in a production facility for any text but a dormitory or
 *     the workshop itself; an operator without a room has no label there, only artwork, which reads as noise ("1",
 *     "74", "1000"), so rested operators were passed over. A one-character misread of a real label still counts.
 * Stop (need_exit) makes every original run_task return true without acting; the hook never loops on that, and
 * prints its stop reasons only from report_result, which MaaCore does not call for a cancelled run.
 *
 * Progress goes to stderr in maa-cli's log format, `[YYYY-MM-DD HH:MM:SS LEVEL] message`.
 *
 * Written against MaaCore v6.23.4 (clang, libc++). The web UI refuses the option when the installed
 * libMaaCore.so lacks one of the four count-mode names below (库存合成 also when it lacks verify or
 * recognize_material); a changed signature under the same name is not detected. Every run of the web UI preloads
 * this object for server_wait.c: without COUNT_VARIABLE and 库存合成's variables each hook here only calls its original.
 *
 * Build: cc -shared -fPIC -O2 -Wall -Wextra -o synthesis_count.so synthesis_count.c stock_craft.c dual_chip.c server_wait.c -ldl
 */

#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#include "synthesis_hook.h"

#define COUNT_VARIABLE "MAA_WEBUI_SYNTHESIS_COUNT"
/* Set for a run with 库存合成 (stock_craft.c). */
#define STOCK_PLANS_VARIABLE "MAA_WEBUI_STOCK_PLANS"
/* Set by the web UI when it rendered native/synthesis_tasks.json into maa-cli's user resource for this run. */
#define READINGS_VARIABLE "MAA_WEBUI_SYNTHESIS_READINGS"
/* An operator's morale is at most 24; a reading above that is a misreading. */
#define MORALE_MAX 24
/* Failed page readings (each after one retry) after which the rest of the run crafts one unit per press. */
#define READING_FAILURES_MAX 2
#define COUNT_MAX 999
#define CORE_LIBRARY "libMaaCore.so"
/* Units of one ingredient crafted for one unit of its parent before the hook gives up: recipes need single-digit
   amounts, so an ingredient still short after this many is not getting closer. */
#define INGREDIENT_CRAFTS_MAX 9

/* The web UI's own tasks (native/synthesis_tasks.json, loaded as maa-cli's user resource): a marker that tells they
   are loaded, the page's numbers (NumberOcrReplace regions) and the 最少 button. read_number with a task MaaCore does
   not know would crash it, so the readings are used only after the marker answered. */
#define TASK_LOADED "MaaWebuiSynthesisLoaded"
#define TASK_FEWEST "MaaWebuiSynthesisFewest"
enum reading {
    READ_COUNT,       /* the selected number, large yellow digits */
    READ_MORALE_COST, /* morale the selection costs (white, on red when overloaded) */
    READ_MONEY_COST,  /* 龙门币 the selection costs (blue; 0 for some recipes) */
    READ_MORALE,      /* the stationed operator's morale left, "16/24" reads 16 */
    READINGS,
};
static const char *const reading_names[READINGS] = {"MaaWebuiSynthesisCount", "MaaWebuiSynthesisMoraleCost", "MaaWebuiSynthesisMoneyCost", "MaaWebuiSynthesisMorale"};

/* asst::MaterialSynthesisTaskPlugin members. The web UI's compatibility check looks for the same names
   (maa_webui/synthesis.py, REQUIRED_SYMBOLS and STOCK_SYMBOLS). */
#define NAME_SYNTHESIZE "_ZN4asst27MaterialSynthesisTaskPlugin19synthesize_materialEiRNSt3__113unordered_setINS1_12basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEENS1_4hashIS8_EENS1_8equal_toIS8_EENS6_IS8_EEEERiRNS_21InfrastProcessingTaskERb"
#define NAME_READ_NUMBER "_ZN4asst27MaterialSynthesisTaskPlugin11read_numberERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE"
#define NAME_RUN_TASK "_ZN4asst27MaterialSynthesisTaskPlugin8run_taskERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEEi"
#define NAME_REPORT_RESULT "_ZN4asst27MaterialSynthesisTaskPlugin13report_resultENS0_6ResultE"
#define NAME_VERIFY "_ZNK4asst27MaterialSynthesisTaskPlugin6verifyENS_7AsstMsgERKN4json5valueE"
#define NAME_RECOGNIZE "_ZN4asst27MaterialSynthesisTaskPlugin18recognize_materialEv"
/* Not the plugin's: called (through the PLT) by InfrastAbstractTask::stationed_in_production_facility, which the
   plugin's operator scan (InfrastProcessingTask::scan_material_synthesis_page) asks for every rested operator, and by
   detect_current_facility_number. Optional: the web UI does not check for it. */
#define NAME_READ_FACILITY "_ZN4asst19InfrastAbstractTask20read_facility_numberERKNS_7infrast4OperE"

_Static_assert(sizeof(struct optional_int) == 8, "std::optional<int> is 8 bytes");
_Static_assert(sizeof(struct libcxx_string) == 3 * sizeof(size_t), "std::string is three words");
_Static_assert(sizeof(struct optional_string) == 4 * sizeof(size_t), "std::optional<std::string> is four words");

/* Reading std::string (libc++, std::__1, default layout, 64-bit little-endian), 24 bytes. Bit 0 of the first byte
   tells the two forms apart:
     long form  (bit 0 set):   size_t capacity_and_flag; size_t size; char *data;
                               the first word is the allocated size with bit 0 set (sizes are even)
     short form (bit 0 clear): unsigned char size_and_flag; char data[23];
                               size = first byte >> 1, at most 22, the text follows at offset 1
   A string uses the short form whenever its text fits, except after reserve() or shrinking, which can leave a short
   text in the long form; so the flag is read, never guessed from the length. */
struct text string_text(const void *string)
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

/* A long-form std::string over a text, for names this hook passes to MaaCore (taken as const&, so it is only read,
   never freed). */
void make_long_string(struct libcxx_string *string, const char *data)
{
    size_t size = strlen(data);
    size_t allocated = ((size + 1) + 15) & ~(size_t)15;
    size_t first = allocated | 1u;
    memcpy(string->bytes, &first, sizeof first);
    memcpy(string->bytes + sizeof(size_t), &size, sizeof size);
    memcpy(string->bytes + 2 * sizeof(size_t), &data, sizeof data);
}

bool text_is(struct text text, const char *name)
{
    size_t size = strlen(name);
    return text.size == size && memcmp(text.data, name, size) == 0;
}

bool optional_id(const struct optional_string *value, char *out, size_t size)
{
    out[0] = '\0';
    if (value->bytes[OPTIONAL_STRING_ENGAGED] != 1) {
        return false;
    }
    struct text text = string_text(value->bytes);
    if (text.size == 0 || text.size >= size) {
        return false;
    }
    memcpy(out, text.data, text.size);
    out[text.size] = '\0';
    return true;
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
    TASK_NO_OPERATOR,
    TASK_LOW_MOOD,
    TASK_INGREDIENT_AVAILABLE,
    TASK_INGREDIENT_UNAVAILABLE,
    TASK_WORKSHOP,
};

static const char *const available_names[] = {TASK_PREFIX "Ingredient1Available", TASK_PREFIX "Ingredient2Available", TASK_PREFIX "Ingredient3Available"};
static const char *const unavailable_names[] = {TASK_PREFIX "Ingredient1Unavailable", TASK_PREFIX "Ingredient2Unavailable", TASK_PREFIX "Ingredient3Unavailable"};

/* The task a name stands for; `ingredient` gets 1 to 3 for the ingredient tasks. */
static enum task classify(const void *name, int *ingredient)
{
    struct text text = string_text(name);
    if (text.size <= sizeof TASK_PREFIX - 1 || memcmp(text.data, TASK_PREFIX, sizeof TASK_PREFIX - 1) != 0) {
        return TASK_OTHER;
    }
    static const struct {
        const char *name;
        enum task task;
    } plain[] = {
        {TASK_PREFIX "RequiredCount", TASK_REQUIRED_COUNT},
        {TASK_PREFIX "Satisfied", TASK_SATISFIED},
        {TASK_PREFIX "Start", TASK_START},
        {TASK_PREFIX "Increase", TASK_INCREASE},
        {TASK_PREFIX "HasParent", TASK_HAS_PARENT},
        {TASK_PREFIX "NoOperator", TASK_NO_OPERATOR},
        {TASK_PREFIX "LowMood", TASK_LOW_MOOD},
        {TASK_PREFIX "Workshop", TASK_WORKSHOP},
    };
    for (size_t index = 0; index < sizeof plain / sizeof plain[0]; ++index) {
        if (text_is(text, plain[index].name)) {
            return plain[index].task;
        }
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

const char *say_prefix = "synthesis count";

static void say_line(const char *prefix, const char *level, const char *format, va_list args) __attribute__((format(printf, 3, 0)));

static void say_line(const char *prefix, const char *level, const char *format, va_list args)
{
    char line[700];
    time_t now = time(NULL);
    struct tm local;
    size_t used = 0;
    if (localtime_r(&now, &local) != NULL) {
        used = strftime(line, sizeof line, "[%Y-%m-%d %H:%M:%S ", &local);
    }
    if (used == 0) {
        used = (size_t)snprintf(line, sizeof line, "[0000-00-00 00:00:00 ");
    }
    int written = snprintf(line + used, sizeof line - used, "%-5s] %s: ", level, prefix);
    if (written > 0 && (size_t)written < sizeof line - used) {
        used += (size_t)written;
        written = vsnprintf(line + used, sizeof line - used, format, args);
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

void say(const char *level, const char *format, ...)
{
    va_list args;
    va_start(args, format);
    say_line(say_prefix, level, format, args);
    va_end(args);
}

void say_as(const char *prefix, const char *level, const char *format, ...)
{
    va_list args;
    va_start(args, format);
    say_line(prefix, level, format, args);
    va_end(args);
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

struct core_functions core;

static void *function_pointer(void *found, void **slot)
{
    /* POSIX: a data pointer from dlsym converts to a function pointer. */
    memcpy(slot, &found, sizeof found);
    return found;
}

/* Looks the originals up in the already loaded libMaaCore.so (by its soname). maa-cli loads it RTLD_LOCAL, so
   RTLD_NEXT would not find them; a lookup through its own handle does, and does not see this object. The four
   count-mode functions are needed; verify and recognize_material only by 库存合成 (when MaaCore lacks them, it
   does not reach the definitions here either). */
bool resolve(void)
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
    void *found[7] = {
        function_pointer(dlsym(library, NAME_SYNTHESIZE), (void **)&core.synthesize),
        function_pointer(dlsym(library, NAME_READ_NUMBER), (void **)&core.read_number),
        function_pointer(dlsym(library, NAME_RUN_TASK), (void **)&core.run_task),
        function_pointer(dlsym(library, NAME_REPORT_RESULT), (void **)&core.report_result),
        function_pointer(dlsym(library, NAME_VERIFY), (void **)&core.verify),
        function_pointer(dlsym(library, NAME_RECOGNIZE), (void **)&core.recognize),
        function_pointer(dlsym(library, NAME_READ_FACILITY), (void **)&core.facility_number),
    };
    dlclose(library); /* NOLOAD took a reference; maa-cli keeps its own */
    if (found[0] == NULL || found[1] == NULL || found[2] == NULL || found[3] == NULL) {
        if (getenv(COUNT_VARIABLE) == NULL && getenv(STOCK_PLANS_VARIABLE) == NULL) {
            /* No crafting in this process (the hook is preloaded for the server wait alone, server_wait.c): every hook
               here then only calls its own original, which MaaCore has whenever it calls that name. */
            core.ok = true;
            return true;
        }
        say("ERROR", "%s lacks a function this hook replaces (MaaCore changed); the hook stops the synthesis without crafting", CORE_LIBRARY);
        return false;
    }
    core.stock = found[4] != NULL && found[5] != NULL;
    core.ok = true;
    return true;
}

bool core_task(void *self, const char *name, int retry_times)
{
    struct libcxx_string string;
    make_long_string(&string, name);
    return core.run_task(self, &string, retry_times);
}

bool core_number(void *self, const char *name, int *value)
{
    struct libcxx_string string;
    make_long_string(&string, name);
    struct optional_int number = core.read_number(self, &string);
    if (!number.engaged) {
        return false;
    }
    *value = number.value;
    return true;
}

/* For checks without a device: 1 when the four originals resolve from inside this object (3 with the two that
   库存合成 needs as well). */
EXPORT int maa_webui_synthesis_count_resolve(void);

int maa_webui_synthesis_count_resolve(void)
{
    return resolve() ? (core.stock ? 3 : 1) : 0;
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
    bool readings; /* READINGS_VARIABLE is 1 */
    int target;
} setting;

static int target_count(void)
{
    if (!setting.read) {
        setting.read = true;
        setting.target = parse_count(getenv(COUNT_VARIABLE), &setting.invalid);
        const char *readings = getenv(READINGS_VARIABLE);
        setting.readings = readings != NULL && strcmp(readings, "1") == 0;
    }
    return setting.target;
}

/* The page read at a number of 1, before the last overload look of a unit: valid for that unit only. */
struct unit_readings {
    bool valid;     /* count 1 and its morale cost read */
    int cost1;      /* morale cost of one unit */
    int money1;     /* 龙门币 cost of one unit, 0 when none or not read */
    bool morale_ok; /* morale read */
    int morale;     /* the operator's morale left */
};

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
    bool before_choice; /* the plugin's next LowMood request is its look before choosing an operator */
    char item[16];  /* the material's id, as recognize_material gave it first in this call; empty until then */
    struct unit_readings unit;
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
    STOP_UNREADABLE,  /* after + the number on the page could not be read back, nor confirmed back at one */
    STOP_OVERLOAD,    /* 超负荷加工 still showed with one unit selected right before 加工 */
};

/* One craft of the opened material, from depth 0 starting to report_result (count mode) or to the end of the item
   (库存合成). The plugin runs on one MaaCore task thread, so plain statics do. */
static struct {
    bool started;
    int target;              /* units of the opened material wanted; 0 while no craft is under way */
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
    int readings;            /* page readings: 0 not tried yet, 1 available, -1 not for this run */
    int reading_failures;
} run;

static bool active(void)
{
    return run.target > 0 && run.frame != NULL;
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

/* The number the plugin gets: always 1. The plugin presses + (number - 1) times and takes every press as done, but
   + does nothing (a 材料不足 toast) when the ingredients do not cover one more; so the plugin's own steps deal with
   one unit, and the hook makes the batch itself, from what it reads back (raise_count). */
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
static struct libcxx_string low_mood_string;
static struct libcxx_string increase_string;
static struct libcxx_string decrease_string;
static struct libcxx_string loaded_string;
static struct libcxx_string fewest_string;
static struct libcxx_string reading_strings[READINGS];

static void make_strings(void)
{
    static bool made;
    if (!made) {
        for (int index = 0; index < 3; ++index) {
            make_long_string(&available_strings[index], available_names[index]);
            make_long_string(&unavailable_strings[index], unavailable_names[index]);
        }
        make_long_string(&no_operator_string, TASK_PREFIX "NoOperator");
        make_long_string(&low_mood_string, TASK_PREFIX "LowMood");
        make_long_string(&increase_string, TASK_PREFIX "Increase");
        make_long_string(&decrease_string, TASK_PREFIX "Decrease");
        make_long_string(&loaded_string, TASK_LOADED);
        make_long_string(&fewest_string, TASK_FEWEST);
        for (int index = 0; index < READINGS; ++index) {
            make_long_string(&reading_strings[index], reading_names[index]);
        }
        made = true;
    }
}

/* Page readings ----------------------------------------------------------------------------------------------- */

/* Whether the web UI's tasks are loaded: asked once per run, through the marker task (an unknown task makes the
   original run_task answer false, also after Stop, before anything else; a known JustReturn task answers true). */
static bool readings_on(struct frame *frame)
{
    if (run.readings == 0) {
        run.readings = -1;
        if (setting.readings) {
            make_strings();
            if (core.run_task(frame->self, &loaded_string, 0)) {
                run.readings = 1;
            } else {
                say("WARN", "the web UI's page readings are not loaded; one unit per press of 加工");
            }
        }
    }
    return run.readings > 0;
}

static void reading_failed(void)
{
    if (++run.reading_failures >= READING_FAILURES_MAX && run.readings > 0) {
        run.readings = -1;
        say("WARN", "the page's numbers could not be read %d times; one unit per press of 加工 from now on", READING_FAILURES_MAX);
    }
}

static bool read_value(struct frame *frame, enum reading which, int *value)
{
    struct optional_int number = core.read_number(frame->self, &reading_strings[which]);
    if (!number.engaged) {
        return false;
    }
    *value = number.value;
    return true;
}

/* Before the last overload look of a unit: the number (must be 1), its morale and 龙门币 cost, and the operator's
   morale; each read once more when missing or out of range. */
static void read_unit(struct frame *frame)
{
    struct unit_readings *unit = &frame->unit;
    memset(unit, 0, sizeof *unit);
    if (!readings_on(frame)) {
        return;
    }
    for (int attempt = 0; attempt < 2 && !unit->valid; ++attempt) {
        int count = 0;
        int cost = 0;
        if (read_value(frame, READ_COUNT, &count) && count == 1 && read_value(frame, READ_MORALE_COST, &cost) && cost >= 1 && cost <= MORALE_MAX) {
            int money = 0;
            unit->cost1 = cost;
            unit->money1 = read_value(frame, READ_MONEY_COST, &money) && money > 0 ? money : 0;
            unit->valid = true;
        }
    }
    if (!unit->valid) {
        reading_failed();
        return;
    }
    for (int attempt = 0; attempt < 2 && !unit->morale_ok; ++attempt) {
        int morale = 0;
        if (read_value(frame, READ_MORALE, &morale) && morale >= 0 && morale <= MORALE_MAX) {
            unit->morale = morale;
            unit->morale_ok = true;
        }
    }
    if (!unit->morale_ok) {
        reading_failed();
    }
}

/* The number on the page, accepted only when it is from 1 to `most` and the morale cost read at it is the cost of
   one unit times it (or the 龙门币 cost is, when that is not 0); read once more, else -1. Never guessed. */
static int confirmed_count(struct frame *frame, int most)
{
    for (int attempt = 0; attempt < 2; ++attempt) {
        int count = 0;
        int cost = 0;
        int money = 0;
        if (!read_value(frame, READ_COUNT, &count) || count < 1 || count > most) {
            continue;
        }
        if (read_value(frame, READ_MORALE_COST, &cost) && cost == frame->unit.cost1 * count) {
            return count;
        }
        if (frame->unit.money1 > 0 && read_value(frame, READ_MONEY_COST, &money) && money == frame->unit.money1 * count) {
            return count;
        }
    }
    reading_failed();
    return -1;
}

/* Back to one unit after a reading that did not fit, so the number on the page is not known: 最少, then one unit
   must be read and confirmed, or the run ends without crafting. */
static int back_to_one(struct frame *frame)
{
    core.run_task(frame->self, &fewest_string, 0);
    if (confirmed_count(frame, 1) == 1) {
        say("INFO", "the number on the page did not read back as expected; back to one unit (depth %d)", frame->depth);
        return 1;
    }
    stop_run(STOP_UNREADABLE, RESULT_NAVIGATION_FAILED, 0, NULL);
    return 0;
}

/* The overload look for `count` units: 2 looks when the page read morale left >= their cost, else 6. */
static int overload_retry(struct frame *frame, int count, int retry_times)
{
    const struct unit_readings *unit = &frame->unit;
    if (unit->valid && unit->morale_ok && unit->morale >= unit->cost1 * count && retry_times > 1) {
        return 1;
    }
    return retry_times > 5 ? retry_times : 5;
}

/* Raises the selection from one unit towards `most` (> 1) before 加工 and returns the number on the page, confirmed
   by reading; 0 when the run must end without crafting. + beyond what the ingredients cover does nothing (a 材料不足
   toast), so fewer than asked is normal. When 超负荷加工 shows, the selection goes down until it is gone. */
static int raise_count(struct frame *frame, int most)
{
    int presses = 0;
    while (presses < most - 1 && core.run_task(frame->self, &increase_string, 0)) {
        ++presses;
    }
    int count = confirmed_count(frame, most);
    if (count < 0) {
        return back_to_one(frame);
    }
    while (core.run_task(frame->self, &low_mood_string, overload_retry(frame, count, 5))) {
        if (count <= 1) {
            stop_run(STOP_OVERLOAD, RESULT_OPERATOR_UNAVAILABLE, 0, NULL);
            return 0;
        }
        core.run_task(frame->self, &decrease_string, 2);
        int lower = confirmed_count(frame, count - 1);
        if (lower < 0) {
            return back_to_one(frame);
        }
        count = lower;
    }
    return count;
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
            snprintf(detail, sizeof detail, "still short after %d batches of it were crafted for one unit of its parent", INGREDIENT_CRAFTS_MAX);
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

/* 加工: one batch, counted when MaaCore saw it through (the obtained-items screen and back to the workshop page),
   with the number read on the page. At depth 0 never more than N in all, and each batch refills the operation
   budget; deeper, one batch per call. Units still wanted are N minus the units crafted, at every depth: a frame
   below depth 0 makes one batch and returns, so its parent's wish is the opened material's; and an ingredient is
   entered only while short for one unit of its parent (stock s < need q), so s + W units never exceed the q * W
   that W parent units need, as long as a craft yields one unit (MaaCore's plugin assumes the same).
   Never with an empty operator slot or with 超负荷加工 showing, at any depth: the plugin's last step before this
   is always a LowMood check taken after any change of operator, for one unit, and a raised batch is checked again
   (raise_count). The plugin's only empty-slot look is a single one at the start of the operator step; when that
   misses and no full-morale operator can be picked, it keeps "the current operator", which is none. So one more
   look here (one screenshot; its tap on a match opens the operator list, and the run ends there). */
static bool start_craft(struct frame *frame, const void *name, int retry_times)
{
    int target = run.target;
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
    int units = 1;
    const struct unit_readings *unit = &frame->unit;
    int wanted = target - run.crafted;
    if (wanted > 1 && unit->valid && unit->morale_ok && run.readings > 0) {
        int most = unit->morale / unit->cost1;
        most = most < wanted ? most : wanted;
        if (most > 1) {
            units = raise_count(frame, most);
            if (units <= 0) {
                return false;
            }
        }
    }
    frame->unit.valid = false; /* read again for the next unit */
    bool done = core.run_task(frame->self, name, retry_times);
    if (!done) {
        run.batch = 0;
        return false;
    }
    const char *item = frame->item[0] != '\0' ? frame->item : "?";
    stock_crafted(frame->item, units);
    if (frame->depth == 0) {
        run.crafted += units;
        run.batch = 0;
        if (run.budget != NULL) {
            *run.budget = run.budget_full;
        }
        say("INFO", "crafted %d [%s] (%d/%d)", units, item, run.crafted, target);
    } else {
        frame->made += units;
        if (frame->position > 0) {
            say("INFO", "crafted %d [%s] of the %s ingredient (depth %d)", units, item, position_name(frame->position), frame->depth);
        } else {
            say("INFO", "crafted %d [%s] ingredient%s (depth %d)", units, item, units == 1 ? "" : "s", frame->depth);
        }
    }
    return true;
}

/* The plugin's LowMood requests: the look before it chooses an operator takes 2 looks (a miss there is caught by
   the last one, which ends the run instead of changing the operator); the last look before 加工 takes 2 only when
   the page read morale left >= the cost of one unit, else the plugin's own 6. */
static bool mood_check(struct frame *frame, const void *name, int retry_times)
{
    if (frame->before_choice) {
        frame->before_choice = false;
        return core.run_task(frame->self, name, retry_times > 1 ? 1 : retry_times);
    }
    read_unit(frame);
    return core.run_task(frame->self, name, overload_retry(frame, 1, retry_times));
}

/* One synthesize_material call inside a craft: the frame for the hooks below, then MaaCore's own. */
static int craft_frame(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    if (depth > 0 && run.stop != STOP_NONE) {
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
    return result;
}

int craft_opened(void *self, int target, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    static bool facility_warned;
    if (core.facility_number == NULL && !facility_warned) {
        facility_warned = true;
        say("WARN", "%s has no read_facility_number; rested operators without a room may be passed over, as MaaCore does", CORE_LIBRARY);
    }
    target_count(); /* reads the readings variable too */
    memset(&run, 0, sizeof run);
    run.started = true;
    run.target = target;
    run.budget = operation_budget;
    run.budget_full = operation_budget != NULL ? *operation_budget : 0;
    int result = craft_frame(self, 0, material_stack, operation_budget, processing_task, operator_selection_initialized);
    run.budget_left = operation_budget != NULL ? *operation_budget : 0;
    run.budget = NULL;
    return result;
}

int craft_crafted(void)
{
    return run.started ? run.crafted : 0;
}

void craft_reset(void)
{
    memset(&run, 0, sizeof run);
}

/* The hooks ----------------------------------------------------------------------------------------------------- */

EXPORT struct optional_int hook_read_number(void *self, const void *task_name) __asm__(NAME_READ_NUMBER);
EXPORT bool hook_run_task(void *self, const void *task_name, int retry_times) __asm__(NAME_RUN_TASK);
EXPORT void hook_report_result(void *self, int result) __asm__(NAME_REPORT_RESULT);
EXPORT bool hook_verify(const void *self, int message, const void *details) __asm__(NAME_VERIFY);
EXPORT struct optional_string hook_recognize_material(void *self) __asm__(NAME_RECOGNIZE);

int hook_synthesize_material(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    if (!resolve()) {
        return RESULT_UNSUPPORTED;
    }
    if (depth == 0 && stock_claims(self)) {
        return stock_run(self, material_stack, operation_budget, processing_task, operator_selection_initialized);
    }
    if (depth > 0 && active()) {
        return craft_frame(self, depth, material_stack, operation_budget, processing_task, operator_selection_initialized);
    }
    int target = target_count();
    if (depth > 0 || target <= 0) {
        if (depth == 0 && setting.invalid && !setting.warned) {
            setting.warned = true;
            say("WARN", "%s is not a whole number from 1 to %d; crafting only what the game says is missing", COUNT_VARIABLE, COUNT_MAX);
        }
        return core.synthesize(self, depth, material_stack, operation_budget, processing_task, operator_selection_initialized);
    }
    say("INFO", "crafting %d of the opened material, %s", target, setting.readings ? "in batches read back from the page" : "one unit at a time");
    int result = craft_opened(self, target, material_stack, operation_budget, processing_task, operator_selection_initialized);
    if (result == RESULT_CANCELLED) {
        say("WARN", "cancelled after %d/%d", run.crafted, target); /* report_result is not called then */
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
        int batch = craft_batch(run.frame->depth == 0 ? run.target - run.crafted : 1 - run.frame->made);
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
    int ingredient = 0;
    enum task task = classify(task_name, &ingredient);
    if (task == TASK_WORKSHOP && stock_skips_check(self)) {
        return true; /* 库存合成 finds the workshop itself */
    }
    if (!active()) {
        return core.run_task(self, task_name, retry_times);
    }
    struct frame *frame = run.frame;
    switch (task) {
    case TASK_SATISFIED:
        if (run.stop != STOP_NONE) {
            return false;
        }
        return frame->depth == 0 ? run.crafted >= run.target : frame->made > 0;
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
            say("ERROR", "refused to press + for MaaCore at depth %d: the hook makes the batches (MaaCore changed?)", frame->depth);
            stop_run(STOP_REFUSED, RESULT_NAVIGATION_FAILED, 0, NULL);
        }
        return false;
    case TASK_NO_OPERATOR: {
        bool empty = core.run_task(self, task_name, retry_times);
        frame->before_choice = !empty; /* with an operator stationed, the plugin's next request is LowMood */
        return empty;
    }
    case TASK_LOW_MOOD:
        if (run.stop != STOP_NONE) {
            return true;
        }
        return mood_check(frame, task_name, retry_times);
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
    case TASK_WORKSHOP:
    case TASK_OTHER:
        break;
    }
    return core.run_task(self, task_name, retry_times);
}

bool hook_verify(const void *self, int message, const void *details)
{
    if (!resolve() || core.verify == NULL) {
        return false; /* not reached: MaaCore without this member does not call it by this name */
    }
    bool answer = core.verify(self, message, details);
    if (answer) {
        stock_counted((void *)self);
    }
    return answer;
}

/* The rooms of the base, as their labels read: 1F01 and 1F02, then four floors of rooms counted from the left (the
   game's base layout; B104, B204, B304 and B401 are the dormitories, B105 the workshop). */
static const char *const base_rooms[] = {
    "1F01", "1F02",
    "B101", "B102", "B103", "B104", "B105", "B106", "B107",
    "B201", "B202", "B203", "B204", "B205", "B206", "B207",
    "B301", "B302", "B303", "B304", "B305", "B306", "B307",
    "B401", "B402", "B403", "B404",
};

/* Whether `text` is `room` or one character away from it: one replaced, missing or extra. */
static bool near_room(struct text text, const char *room)
{
    size_t length = strlen(room);
    if (text.size > length + 1 || text.size + 1 < length) {
        return false;
    }
    size_t at = 0;
    size_t in_room = 0;
    int edits = 0;
    while (at < text.size || in_room < length) {
        if (at < text.size && in_room < length && text.data[at] == room[in_room]) {
            ++at;
            ++in_room;
            continue;
        }
        if (++edits > 1) {
            return false;
        }
        /* With one character more or less, skipping it at the first difference is enough. */
        at += text.size >= length;
        in_room += text.size <= length;
    }
    return true;
}

/* A label reading that names a room, also with one character misread. The 64 real labels in the device's logs were
   read exactly every time; the noise of an empty label area there ('', '1', '74', '200', '1000', ...) was never one
   character away from a room. Its length tells nothing (noise of four digits too), the list of rooms does. */
static bool is_room(struct text text)
{
    for (size_t index = 0; index < sizeof base_rooms / sizeof base_rooms[0]; ++index) {
        if (near_room(text, base_rooms[index])) {
            return true;
        }
    }
    return false;
}

/* Empties a std::string in place, as clear() does: the size 0 and the terminator, a long form's allocation kept for
   its owner to free. */
static void clear_string(struct libcxx_string *string)
{
    if (string->bytes[0] & 1u) {
        size_t size = 0;
        char *data;
        memcpy(string->bytes + sizeof(size_t), &size, sizeof size);
        memcpy(&data, string->bytes + 2 * sizeof(size_t), sizeof data);
        data[0] = '\0';
    } else {
        string->bytes[0] = 0;
        string->bytes[1] = '\0';
    }
}

EXPORT struct libcxx_string hook_read_facility_number(const void *oper) __asm__(NAME_READ_FACILITY);

struct libcxx_string hook_read_facility_number(const void *oper)
{
    resolve();
    if (core.facility_number == NULL) {
        /* Not reached: MaaCore calls this name only when it has it. A non-empty reading keeps the operator out. */
        struct libcxx_string unknown;
        memset(&unknown, 0, sizeof unknown);
        unknown.bytes[0] = 1u << 1;
        unknown.bytes[1] = '?';
        return unknown;
    }
    struct libcxx_string label = core.facility_number(oper);
    if (active() && !is_room(string_text(&label))) {
        clear_string(&label); /* an empty reading is MaaCore's own "not stationed" */
    }
    return label;
}

struct optional_string hook_recognize_material(void *self)
{
    struct optional_string none;
    memset(&none, 0, sizeof none);
    if (!resolve() || core.recognize == NULL) {
        return none; /* the plugin stops (Unsupported) without crafting */
    }
    struct optional_string value = core.recognize(self);
    if (!active()) {
        return value;
    }
    char id[sizeof run.frame->item];
    if (!optional_id(&value, id, sizeof id)) {
        return value;
    }
    const char *expected = stock_expected();
    if (run.frame->depth == 0 && expected != NULL && strcmp(id, expected) != 0) {
        /* 库存合成: never a unit of another material than the plan's item (ids are short strings: nothing to free) */
        say("WARN", "the opened recipe is %s, not the planned %s; nothing is crafted here", id, expected);
        return none;
    }
    if (run.frame->item[0] == '\0') {
        memcpy(run.frame->item, id, sizeof id);
    }
    return value;
}

void craft_say_stop_detail(void)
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
    case STOP_UNREADABLE:
        say("WARN", "%s: after + the number on the page could not be read back, nor confirmed back at one unit; nothing more is crafted", where);
        break;
    case STOP_OVERLOAD:
        say("WARN", "%s: 超负荷加工 still showed with one unit selected right before 加工; nothing is crafted overloaded", where);
        break;
    case STOP_NONE:
    case STOP_RESULT:
    case STOP_REFUSED:
        break;
    }
}

const char *craft_end_reason(int result)
{
    switch (run.stop) {
    case STOP_GREY:
        return "an ingredient is short and the game does not offer to craft it";
    case STOP_NO_PROGRESS:
        return "an ingredient stayed short";
    case STOP_NO_PARENT:
        return "could not return to the parent recipe";
    case STOP_EMPTY_SLOT:
        return "no workshop operator with full morale is left (the slot is empty)";
    case STOP_UNREADABLE:
        return "the number on the page could not be read";
    case STOP_OVERLOAD:
        return "no workshop operator with full morale is left (overloaded)";
    case STOP_REFUSED:
        return "refused a step that would craft more than asked";
    case STOP_NONE:
    case STOP_RESULT:
        break;
    }
    switch (result) {
    case RESULT_COMPLETED:
        return NULL;
    case RESULT_INSUFFICIENT_RESOURCES:
        if (run.started && run.budget_left <= 0) {
            static char budget[120];
            snprintf(budget, sizeof budget, "operation limit (%d steps without finishing a unit of the opened material)", run.budget_full);
            return budget;
        }
        return "insufficient ingredients or a processing limit (recipe depth or a recipe cycle)";
    case RESULT_OPERATOR_UNAVAILABLE:
        return "no workshop operator with full morale is left";
    case RESULT_UNSUPPORTED:
        return "unsupported (material or page not recognised)";
    case RESULT_NAVIGATION_FAILED:
        return "the workshop page was not recognised";
    case RESULT_CANCELLED:
        return "cancelled";
    default:
        return "an unknown result";
    }
}

void hook_report_result(void *self, int result)
{
    if (!resolve()) {
        return;
    }
    if (stock_reports(self)) {
        core.report_result(self, result);
        return;
    }
    int target = target_count();
    if (target > 0) {
        int crafted = craft_crafted();
        craft_say_stop_detail();
        const char *reason = craft_end_reason(result);
        if (reason == NULL) {
            say("INFO", "done: crafted %d/%d", crafted, target);
        } else if (run.stop == STOP_NONE && result == RESULT_CANCELLED) {
            say("WARN", "cancelled after %d/%d", crafted, target);
        } else {
            say("WARN", "stopped after %d/%d: %s", crafted, target, reason);
        }
        craft_reset();
    }
    core.report_result(self, result);
}
