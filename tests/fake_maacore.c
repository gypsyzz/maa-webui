/*
 * A stand-in for libMaaCore.so, for tests/test_synthesis_hook.py: it exports the four member functions that
 * native/synthesis_count.c replaces, under their mangled names, and calls them through its PLT, as the real library
 * does. Behind them are a model of the workshop page and of the material synthesis plugin's loop (MaaCore v6.23.4,
 * DESIGN 7.1). tests/fake_maacore_driver.c loads it the way maa-cli loads MaaCore and calls fake_run().
 *
 * The page, as the game shows it:
 *   T (the opened material, depth 0): ingredients A (top), B (lower left), C (lower right)
 *   A: ingredients A1 (top), A2 (lower left)        A1: ingredient X (top)
 * - A short ingredient is labelled 可加工 (yellow, a tap opens its recipe one level down, with a return arrow) when
 *   it can be crafted, else 去查看 (grey). Labels count for the number on the page (at least 1).
 * - The number starts at 1 when the ingredients cover one unit, else at 0 (加工 is dark then). + beyond what the
 *   ingredients cover does nothing (a toast). After 加工 or a change of operator it starts again.
 * - 需加工 (the missing number) and 已满足 at depth 0 follow `required`; on a recipe entered from a yellow label,
 *   `sub` decides: shortage (the number the parent's count lacks, 已满足 once covered) or badge (已满足 from the
 *   start, no number).
 * - The workshop operator: 加工 works with too little morale (超负荷加工 is shown) and with no operator at all, as in
 *   the game; every such unit is counted in `overloaded` and `no_operator`, which a correct run leaves at 0.
 *
 * Arguments, `key=value`: required (default 3, -1 for none shown); sub (shortage or badge); arrow (0: no return
 * arrow on entered recipes); T, A, B, C, A1, A2, X (stock: default 0 for T, 1000 for the rest); need_<M> (units of
 * M per unit of its parent, default 1); craft_<M> (1: M can be crafted, default 1 for A only); operator (morale of
 * the stationed operator in units, -1 for none, default -1); spares (full-morale operators in the list, default
 * 1000); per (units each of them can make, default 1000); miss_slot (that many looks at an empty operator slot
 * miss it); cancel_after (Stop after that many units in all);
 * strings (canonical: std::string as libc++ makes it, spare: every name in the long form with spare capacity).
 *
 * Prints to stdout: the probe names that reached the original (`probe=`), report_result's argument, per material
 * the stock at the end and the units consumed and produced, every unit made as depth:material (`units=`), the
 * numbers read_number gave the loop, operator changes, overloaded and operator-less units, and the budget left.
 */

#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define EXPORT __attribute__((visibility("default"), noinline))

#define NAME_SYNTHESIZE "_ZN4asst27MaterialSynthesisTaskPlugin19synthesize_materialEiRNSt3__113unordered_setINS1_12basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEENS1_4hashIS8_EENS1_8equal_toIS8_EENS6_IS8_EEEERiRNS_21InfrastProcessingTaskERb"
#define NAME_READ_NUMBER "_ZN4asst27MaterialSynthesisTaskPlugin11read_numberERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEE"
#define NAME_RUN_TASK "_ZN4asst27MaterialSynthesisTaskPlugin8run_taskERKNSt3__112basic_stringIcNS1_11char_traitsIcEENS1_9allocatorIcEEEEi"
#define NAME_REPORT_RESULT "_ZN4asst27MaterialSynthesisTaskPlugin13report_resultENS0_6ResultE"

enum result { COMPLETED, INSUFFICIENT_RESOURCES, OPERATOR_UNAVAILABLE, UNSUPPORTED, NAVIGATION_FAILED, CANCELLED };

struct optional_int {
    int32_t value;
    uint8_t engaged;
    uint8_t padding[3];
};

EXPORT int synthesize_material(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized) __asm__(NAME_SYNTHESIZE);
EXPORT struct optional_int read_number(void *self, const void *task_name) __asm__(NAME_READ_NUMBER);
EXPORT bool run_task(void *self, const void *task_name, int retry_times) __asm__(NAME_RUN_TASK);
EXPORT void report_result(void *self, int result) __asm__(NAME_REPORT_RESULT);
EXPORT int fake_run(int argc, char **argv);

/* std::string in libc++'s layout ------------------------------------------------------------------------------ */

struct libcxx_string {
    unsigned char bytes[24];
};

static bool spare_strings;

/* A std::string over `text` (static storage): the short form when it fits, like libc++, unless every name goes
   long with spare capacity. */
static struct libcxx_string make_string(const char *text)
{
    struct libcxx_string string;
    size_t size = strlen(text);
    memset(&string, 0, sizeof string);
    if (size <= 22 && !spare_strings) {
        string.bytes[0] = (unsigned char)(size << 1);
        memcpy(string.bytes + 1, text, size);
        return string;
    }
    size_t allocated = ((size + 1 + 15) & ~(size_t)15) + (spare_strings ? 64 : 0);
    size_t first = allocated | 1u;
    memcpy(string.bytes, &first, sizeof first);
    memcpy(string.bytes + 8, &size, sizeof size);
    memcpy(string.bytes + 16, &text, sizeof text);
    return string;
}

static void read_string(const void *string, char *out, size_t out_size)
{
    const unsigned char *bytes = string;
    const char *data;
    size_t size;
    if (bytes[0] & 1u) {
        memcpy(&size, bytes + 8, sizeof size);
        memcpy(&data, bytes + 16, sizeof data);
    } else {
        size = bytes[0] >> 1;
        data = (const char *)bytes + 1;
    }
    if (size >= out_size) {
        size = out_size - 1;
    }
    memcpy(out, data, size);
    out[size] = '\0';
}

/* The page ------------------------------------------------------------------------------------------------------ */

enum { T, A, B, C, A1, A2, X, MATERIALS };
static const char *const material_names[MATERIALS] = {"T", "A", "B", "C", "A1", "A2", "X"};
static const int children[MATERIALS][3] = {{A, B, C}, {A1, A2, -1}, {-1, -1, -1}, {-1, -1, -1}, {X, -1, -1}, {-1, -1, -1}, {-1, -1, -1}};

static struct {
    int stock[MATERIALS];
    int need[MATERIALS];
    bool craftable[MATERIALS];
    int consumed[MATERIALS];
    int produced[MATERIALS];
    int required;
    bool sub_badge;
    bool arrow;
    int pages[16];
    int count[16];
    int depth;
    bool stationed;
    int morale;
    int spares;
    int per_operator;
    int operator_changes;
    int overloaded;
    int no_operator;
    int units;
    int cancel_after;
    int missed_slot_looks;
    bool exiting;
    char unit_log[8192];
    char numbers[8192];
    char unknown[1024];
} page;

static void append(char *buffer, size_t size, const char *text)
{
    size_t used = strlen(buffer);
    snprintf(buffer + used, size - used, "%s", text);
}

static int current(void)
{
    return page.pages[page.depth];
}

static bool covers(int units)
{
    for (int position = 0; position < 3; ++position) {
        int child = children[current()][position];
        if (child >= 0 && page.stock[child] < page.need[child] * units) {
            return false;
        }
    }
    return true;
}

/* The number when a recipe is shown (entered, returned to, after 加工 or an operator change). */
static void reset_count(void)
{
    page.count[page.depth] = covers(1) ? 1 : 0;
}

enum label { LABEL_NONE, LABEL_AVAILABLE, LABEL_UNAVAILABLE };

static enum label ingredient_label(int position)
{
    int child = children[current()][position - 1];
    int units = page.count[page.depth] > 0 ? page.count[page.depth] : 1;
    if (child < 0 || page.stock[child] >= page.need[child] * units) {
        return LABEL_NONE;
    }
    return page.craftable[child] ? LABEL_AVAILABLE : LABEL_UNAVAILABLE;
}

/* 需加工 on the page, -1 when none is shown. */
static int missing_number(void)
{
    if (page.depth == 0) {
        if (page.required < 0) {
            return -1;
        }
        int left = page.required - page.produced[T];
        return left > 0 ? left : -1;
    }
    if (page.sub_badge) {
        return -1;
    }
    int material = current();
    int parent_units = page.count[page.depth - 1] > 0 ? page.count[page.depth - 1] : 1;
    int left = page.need[material] * parent_units - page.stock[material];
    return left > 0 ? left : -1;
}

static bool satisfied_badge(void)
{
    if (page.depth == 0) {
        return page.required >= 0 && page.produced[T] >= page.required;
    }
    return page.sub_badge || missing_number() < 0;
}

static bool low_mood(void)
{
    return page.stationed && page.count[page.depth] > page.morale;
}

/* InfrastProcessingTask::select_operator: keeps a stationed operator with full morale on the first pick, else
   stations a full-morale one from the list (the number starts again). False when the list has none. */
static bool select_operator(bool first_pick, bool *changed)
{
    *changed = false;
    if (first_pick && page.stationed && page.morale >= page.per_operator) {
        return true;
    }
    if (page.spares <= 0) {
        return false;
    }
    --page.spares;
    page.stationed = true;
    page.morale = page.per_operator;
    ++page.operator_changes;
    reset_count();
    *changed = true;
    return true;
}

/* The exported members -------------------------------------------------------------------------------------------- */

#define PREFIX "MiniGame@MaterialSynthesis@"

static bool is(const char *name, const char *suffix)
{
    return strncmp(name, PREFIX, sizeof PREFIX - 1) == 0 && strcmp(name + sizeof PREFIX - 1, suffix) == 0;
}

static bool craft(void)
{
    int units = page.count[page.depth];
    if (units < 1 || !covers(units)) {
        return false; /* 加工 is dark */
    }
    for (int position = 0; position < 3; ++position) {
        int child = children[current()][position];
        if (child >= 0) {
            page.stock[child] -= page.need[child] * units;
            page.consumed[child] += page.need[child] * units;
        }
    }
    page.stock[current()] += units;
    page.produced[current()] += units;
    if (!page.stationed) {
        page.no_operator += units;
    } else if (units > page.morale) {
        page.overloaded += units - page.morale;
        page.morale = 0;
    } else {
        page.morale -= units;
    }
    char entry[32];
    snprintf(entry, sizeof entry, "%d:%s%s,", page.depth, material_names[current()], units > 1 ? "*n" : "");
    append(page.unit_log, sizeof page.unit_log, entry);
    page.units += units;
    if (page.cancel_after > 0 && page.units >= page.cancel_after) {
        page.exiting = true; /* Stop pressed while this unit was being made */
    }
    reset_count();
    return true;
}

bool run_task(void *self, const void *task_name, int retry_times)
{
    (void)self;
    (void)retry_times;
    if (page.exiting) {
        return true; /* ProcessTask: need_exit() is NodeStatus::Interrupted, which run() returns as true */
    }
    char name[128];
    read_string(task_name, name, sizeof name);
    if (is(name, "Workshop") || is(name, "OpenOperatorList") || is(name, "ReturnFromOperatorList")) {
        return true;
    }
    if (is(name, "Satisfied")) {
        return satisfied_badge();
    }
    for (int position = 1; position <= 3; ++position) {
        char available[64];
        char unavailable[64];
        snprintf(available, sizeof available, "Ingredient%dAvailable", position);
        snprintf(unavailable, sizeof unavailable, "Ingredient%dUnavailable", position);
        if (is(name, available)) {
            if (ingredient_label(position) != LABEL_AVAILABLE) {
                return false;
            }
            int child = children[current()][position - 1];
            ++page.depth;
            page.pages[page.depth] = child;
            reset_count();
            return true;
        }
        if (is(name, unavailable)) {
            return ingredient_label(position) == LABEL_UNAVAILABLE;
        }
    }
    if (is(name, "Increase")) {
        if (covers(page.count[page.depth] + 1)) {
            ++page.count[page.depth]; /* else only a 材料不足 toast */
        }
        return true;
    }
    if (is(name, "Decrease")) {
        if (page.count[page.depth] > 1) {
            --page.count[page.depth];
        }
        return true;
    }
    if (is(name, "NoOperator")) {
        if (!page.stationed && page.missed_slot_looks > 0) {
            --page.missed_slot_looks; /* a recognition miss */
            return false;
        }
        return !page.stationed; /* a tap on the empty slot opens the operator list */
    }
    if (is(name, "LowMood")) {
        return low_mood();
    }
    if (is(name, "Start")) {
        return craft();
    }
    if (is(name, "HasParent")) {
        if (page.depth == 0 || !page.arrow) {
            return false;
        }
        --page.depth;
        reset_count();
        return true;
    }
    append(page.unknown, sizeof page.unknown, name);
    append(page.unknown, sizeof page.unknown, "|");
    return false;
}

struct optional_int read_number(void *self, const void *task_name)
{
    (void)self;
    struct optional_int number = {0, 0, {0, 0, 0}};
    char name[128];
    read_string(task_name, name, sizeof name);
    int missing = missing_number();
    if (is(name, "RequiredCount") && missing >= 0) {
        number.value = missing;
        number.engaged = 1;
    }
    return number;
}

void report_result(void *self, int result)
{
    (void)self;
    printf("report_result=%d\n", result);
}

/* The plugin's own nested call, kept out of synthesize_material: a compiler binds a function's call to itself
   directly, while the real library's goes through the PLT like every other call to these members. */
__attribute__((noinline)) static int nested(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    return synthesize_material(self, depth, material_stack, operation_budget, processing_task, operator_selection_initialized);
}

/* The plugin's loop, as a model of MaterialSynthesisTaskPlugin::synthesize_material. */
int synthesize_material(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    struct libcxx_string workshop = make_string(PREFIX "Workshop");
    struct libcxx_string satisfied = make_string(PREFIX "Satisfied");
    struct libcxx_string required = make_string(PREFIX "RequiredCount");
    struct libcxx_string increase = make_string(PREFIX "Increase");
    struct libcxx_string decrease = make_string(PREFIX "Decrease");
    struct libcxx_string no_operator = make_string(PREFIX "NoOperator");
    struct libcxx_string low = make_string(PREFIX "LowMood");
    struct libcxx_string open_list = make_string(PREFIX "OpenOperatorList");
    struct libcxx_string start = make_string(PREFIX "Start");
    struct libcxx_string has_parent = make_string(PREFIX "HasParent");
    static const char *const available[] = {PREFIX "Ingredient1Available", PREFIX "Ingredient2Available", PREFIX "Ingredient3Available"};
    static const char *const unavailable[] = {PREFIX "Ingredient1Unavailable", PREFIX "Ingredient2Unavailable", PREFIX "Ingredient3Unavailable"};

    if (page.exiting) {
        return CANCELLED;
    }
    if (depth >= 8 || *operation_budget <= 0) {
        return INSUFFICIENT_RESOURCES;
    }
    if (!run_task(self, &workshop, 5)) {
        return NAVIGATION_FAILED;
    }
    int material = current();
    int result = COMPLETED;
    while (!page.exiting) {
        if (run_task(self, &satisfied, 5)) {
            break;
        }
        if (*operation_budget <= 0) {
            result = INSUFFICIENT_RESOURCES;
            break;
        }
        --*operation_budget;
        if (!run_task(self, &workshop, 5)) {
            result = NAVIGATION_FAILED;
            break;
        }
        struct optional_int count = read_number(self, &required);
        if (current() != material || !count.engaged || count.value <= 0) {
            result = UNSUPPORTED;
            break;
        }
        char entry[32];
        snprintf(entry, sizeof entry, "%d:%d,", depth, count.value);
        append(page.numbers, sizeof page.numbers, entry);
        for (int position = 0; position < 3; ++position) {
            struct libcxx_string yes = make_string(available[position]);
            struct libcxx_string no = make_string(unavailable[position]);
            if (run_task(self, &yes, 0)) {
                result = nested(self, depth + 1, material_stack, operation_budget, processing_task, operator_selection_initialized);
                if (result != COMPLETED) {
                    break;
                }
                if (current() != material) {
                    result = NAVIGATION_FAILED;
                    break;
                }
            } else if (run_task(self, &no, 5)) {
                result = INSUFFICIENT_RESOURCES;
                break;
            }
        }
        if (result != COMPLETED) {
            break;
        }
        int batch = count.value < 24 ? count.value : 24;
        int selected = 1;
        for (; selected < batch; ++selected) {
            if (page.exiting) {
                result = CANCELLED;
                break;
            }
            if (!run_task(self, &increase, 0)) {
                result = NAVIGATION_FAILED;
                break;
            }
        }
        if (result != COMPLETED) {
            break;
        }
        bool missing = run_task(self, &no_operator, 0);
        bool mood = !missing && run_task(self, &low, 5);
        bool changed = false;
        if (!*operator_selection_initialized || missing || mood) {
            if (!missing && !run_task(self, &open_list, 3)) {
                result = NAVIGATION_FAILED;
                break;
            }
            if (!select_operator(!*operator_selection_initialized, &changed)) {
                if (page.exiting) {
                    result = CANCELLED;
                    break;
                }
                run_task(self, &workshop, 5); /* return_to_workshop */
                if (missing) {
                    result = OPERATOR_UNAVAILABLE;
                    break;
                }
            }
            *operator_selection_initialized = true;
        }
        if (changed) {
            selected = 1;
            while (selected < batch && !page.exiting) {
                if (!run_task(self, &increase, 10)) {
                    result = NAVIGATION_FAILED;
                    break;
                }
                ++selected;
                if (run_task(self, &low, 5)) {
                    run_task(self, &decrease, 2);
                    --selected;
                    break;
                }
            }
        }
        if (result != COMPLETED) {
            break;
        }
        while (selected > 1 && run_task(self, &low, 5) && !page.exiting) {
            run_task(self, &decrease, 2);
            --selected;
        }
        if (page.exiting) {
            result = CANCELLED;
            break;
        }
        if (run_task(self, &low, 5)) {
            result = OPERATOR_UNAVAILABLE;
            break;
        }
        if (!run_task(self, &start, 3) || !run_task(self, &workshop, 5)) {
            result = NAVIGATION_FAILED;
            break;
        }
        if (run_task(self, &satisfied, 5)) {
            break;
        }
    }
    if (page.exiting) {
        return CANCELLED;
    }
    if (result != COMPLETED) {
        return result;
    }
    if (depth > 0 && (!run_task(self, &has_parent, 3) || !run_task(self, &workshop, 5))) {
        return NAVIGATION_FAILED;
    }
    return COMPLETED;
}

/* Entry point for the driver ------------------------------------------------------------------------------------- */

static void configure(int argc, char **argv)
{
    memset(&page, 0, sizeof page);
    for (int material = 0; material < MATERIALS; ++material) {
        page.stock[material] = material == T ? 0 : 1000;
        page.need[material] = 1;
        page.craftable[material] = material == A;
    }
    page.required = 3;
    page.arrow = true;
    page.spares = 1000;
    page.per_operator = 1000;
    int morale = -1;
    for (int index = 0; index < argc; ++index) {
        char key[64];
        char value[64];
        if (sscanf(argv[index], "%63[^=]=%63s", key, value) != 2) {
            fprintf(stderr, "fake: bad argument %s\n", argv[index]);
            exit(2);
        }
        int number = atoi(value);
        bool known = true;
        if (strcmp(key, "required") == 0) {
            page.required = number;
        } else if (strcmp(key, "sub") == 0) {
            page.sub_badge = strcmp(value, "badge") == 0;
        } else if (strcmp(key, "arrow") == 0) {
            page.arrow = number != 0;
        } else if (strcmp(key, "operator") == 0) {
            morale = number;
        } else if (strcmp(key, "spares") == 0) {
            page.spares = number;
        } else if (strcmp(key, "per") == 0) {
            page.per_operator = number;
        } else if (strcmp(key, "cancel_after") == 0) {
            page.cancel_after = number;
        } else if (strcmp(key, "miss_slot") == 0) {
            page.missed_slot_looks = number;
        } else if (strcmp(key, "strings") == 0) {
            spare_strings = strcmp(value, "spare") == 0;
        } else {
            known = false;
            for (int material = 0; material < MATERIALS; ++material) {
                char need[16];
                char craft_key[16];
                snprintf(need, sizeof need, "need_%s", material_names[material]);
                snprintf(craft_key, sizeof craft_key, "craft_%s", material_names[material]);
                if (strcmp(key, material_names[material]) == 0) {
                    page.stock[material] = number;
                    known = true;
                } else if (strcmp(key, need) == 0) {
                    page.need[material] = number;
                    known = true;
                } else if (strcmp(key, craft_key) == 0) {
                    page.craftable[material] = number != 0;
                    known = true;
                }
            }
        }
        if (!known) {
            fprintf(stderr, "fake: unknown key %s\n", key);
            exit(2);
        }
    }
    page.stationed = morale >= 0;
    page.morale = morale < 0 ? 0 : morale;
    page.pages[0] = T;
    page.depth = 0;
    reset_count();
}

/* MaterialSynthesisTaskPlugin::_run: start on the workshop page, 64 operations, depth 0, report unless stopped. */
int fake_run(int argc, char **argv)
{
    configure(argc, argv);
    char self[64] = {0};
    char material_stack[64] = {0};
    char processing_task[64] = {0};

    /* Names of both std::string forms (5, 22 and 23 characters), before anything else: they reach the original
       unchanged. */
    static const char *const probes[] = {"Begin", "MiniGame@Synthesis@Cut", "MiniGame@Synthesis@Long", PREFIX "Material"};
    for (size_t index = 0; index < sizeof probes / sizeof probes[0]; ++index) {
        struct libcxx_string probe = make_string(probes[index]);
        run_task(self, &probe, 0);
    }
    printf("probe=%s\n", page.unknown);
    page.unknown[0] = '\0';

    struct libcxx_string workshop = make_string(PREFIX "Workshop");
    int result;
    int budget = 64;
    if (!run_task(self, &workshop, 5)) {
        result = NAVIGATION_FAILED;
    } else {
        bool initialized = false;
        result = synthesize_material(self, 0, material_stack, &budget, processing_task, &initialized);
    }
    if (result != CANCELLED && !page.exiting) {
        report_result(self, result);
    }
    printf("result=%d\n", result);
    for (int material = 0; material < MATERIALS; ++material) {
        printf("%s=%d,-%d,+%d\n", material_names[material], page.stock[material], page.consumed[material], page.produced[material]);
    }
    printf("units=%s\n", page.unit_log);
    printf("numbers=%s\n", page.numbers);
    printf("operator_changes=%d\n", page.operator_changes);
    printf("overloaded=%d\n", page.overloaded);
    printf("no_operator=%d\n", page.no_operator);
    printf("budget=%d\n", budget);
    printf("unknown=%s\n", page.unknown);
    fflush(stdout);
    return 0;
}
