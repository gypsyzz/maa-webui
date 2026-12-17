/*
 * A stand-in for libMaaCore.so, for tests/test_synthesis_hook.py and tests/test_stock_hook.py: it exports the six
 * member functions that native/synthesis_count.c replaces, under their mangled names, and calls them through its PLT
 * (verify through a table of function pointers, as the real library calls it through the plugin's vtable), as the
 * real library does. Behind them are a model of the workshop page and of the material synthesis plugin's loop (MaaCore v6.23.4,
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
 * - The workshop operator: a unit of M costs cost_<M> morale; 超负荷加工 shows while the number times that is more
 *   than the operator's morale left. 加工 works with too little morale and with no operator at all, as in the game;
 *   every such unit is counted in `overloaded` and `no_operator`, which a correct run leaves at 0.
 * - Page numbers for the web UI's own tasks (native/synthesis_tasks.json): the number, its morale cost (0 with no
 *   operator), its 龙门币 cost, the operator's morale (none with no operator), and 最少 (back to 1, or 0 when short).
 *   With user_resource=0 the tasks are unknown: the marker answers false and a reading aborts, as MaaCore crashes.
 *   ocr_count, ocr_cost, ocr_money, ocr_morale make readings fail: <scope>_<kind>, scope all (every reading),
 *   raised (while the number is above 1; any reading for ocr_morale) or once (the first such reading), kind none
 *   (nothing read), wrong (the last digit changed) or drop (the last digit missing).
 *
 * 库存合成 (DESIGN 7.2): the materials have item ids (T 90001, A 90002, B 90003, C 90004, A1 90005, A2 90006,
 * X 90007), which recognize_material reads off the recipe page shown. Screens: home, base, workshop facility, another
 * facility, recipe page, list; the web UI's navigation tasks (MaaWebuiStock*) move between them as on the device
 * (InfrastBegin to the base view, the back arrow one level up, the workshop's tile, the bottom left button, the centre
 * hexagon, the category tabs, a swipe of the list, MaaWebuiStockFind<id> on a row). MaaWebuiStockNever never matches.
 * queue (c: a Custom run of the plugin's entry task: verify is asked for three messages and answers true for one, then
 * the plugin runs; o: OperProgress, the plugin run without verify) runs the plugin several times in one process; without
 * it, one plugin run as OperProgress makes it. More keys: screen (home, base, facility, other, recipe, list; default
 * recipe), opened (the material of a recipe page shown at the start: T, or none), swipes_<M> (the swipes of the list
 * after which M's row is on screen, default 0; -1: never), list_<M> (0: M is not in the list), tile_wrong (that many
 * taps on the workshop's tile open another facility), base_fails (1: InfrastBegin never reaches the base view),
 * late_reward (N: the Nth craft's 获得物资 screen comes after MaaCore stopped looking and stays open),
 * misread_<M> (M's recipe page is recognised as the next material), stop_at (<task>:<n>: Stop while that task is asked
 * for the n-th time; it answers true like everything after Stop).
 * The workshop's facility view has the panel of 进驻信息 (its tap opens it, or closes it when open; the game remembers it
 * open when the room is left): 清空 there takes the operator out, whatever their morale; with the panel open the bottom
 * left button's first tap only closes it. panel (1: open at the start), info_lost, clear_lost and button_lost (that
 * many taps of 进驻信息, 清空 or the bottom left button in that view the game does not take); taps at 进驻信息's or 清空's
 * place anywhere else are counted (`stray=`).
 * The operator list's room labels: labels=<reading>,<reading>,... (the text of each rested operator's label area after
 * MaaCore's filter, empty for none) makes the plugin's first operator choice of a run scan them, as
 * InfrastProcessingTask::scan_material_synthesis_page does: stationed_in_production_facility (exported, through the
 * PLT) calls read_facility_number (exported, through the PLT) and skips any reading but '' and a dormitory; the
 * rest are the run's spares. labels=all reads every text of 0 to 5 characters of [BF0-9] instead. Built with
 * -DFAKE_NO_FACILITY_NUMBER it has no read_facility_number, as a MaaCore without the symbol; with
 * -DFAKE_CHANGED_REPORT_RESULT its report_result has another mangled name, as a MaaCore that changed it.
 * Prints `facility_kept=` (the readings that came back non-empty), `facility_bad=` (that came back changed but not
 * empty) and `facility_reads=`.
 *
 * Arguments, `key=value`: required (default 3, -1 for none shown); sub (shortage or badge); arrow (0: no return
 * arrow on entered recipes); T, A, B, C, A1, A2, X (stock: default 0 for T, 1000 for the rest); need_<M> (units of
 * M per unit of its parent, default 1); craft_<M> (1: M can be crafted, default 1 for A only); operator (morale of
 * the stationed operator, -1 for none, default -1); spares (full-morale operators in the list, default 1000); per
 * (morale of each of them, default 1000); cost_<M> (morale per unit, default 1); money_<M> (龙门币 per unit,
 * default 0); user_resource (default 1); miss_slot (that many looks at an empty operator slot
 * miss it); cancel_after (Stop after that many units in all);
 * strings (canonical: std::string as libc++ makes it, spare: every name in the long form with spare capacity).
 *
 * Prints to stdout: the probe names that reached the original (`probe=`), report_result's argument, per material
 * the stock at the end and the units consumed and produced, every unit made as depth:material (`units=`), the
 * numbers read_number gave the loop, operator changes, overloaded and operator-less units, the budget left, and per
 * task that reached the original: calls, looks (screenshots: 1 for a match, retry + 1 for none, 0 for JustReturn
 * and after Stop) and matches (`call <name> <calls> <looks> <hits>`, `read <name> <calls>`).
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
#ifdef FAKE_CHANGED_REPORT_RESULT
/* A MaaCore whose report_result changed its parameters: the name the hook replaces is not there. */
#define NAME_REPORT_RESULT "_ZN4asst27MaterialSynthesisTaskPlugin13report_resultENS0_6ResultEb"
#else
#define NAME_REPORT_RESULT "_ZN4asst27MaterialSynthesisTaskPlugin13report_resultENS0_6ResultE"
#endif
#define NAME_VERIFY "_ZNK4asst27MaterialSynthesisTaskPlugin6verifyENS_7AsstMsgERKN4json5valueE"
#define NAME_RECOGNIZE "_ZN4asst27MaterialSynthesisTaskPlugin18recognize_materialEv"
#define NAME_READ_FACILITY "_ZN4asst19InfrastAbstractTask20read_facility_numberERKNS_7infrast4OperE"
#define NAME_STATIONED "_ZNK4asst19InfrastAbstractTask32stationed_in_production_facilityERKNS_7infrast4OperE"

enum result { COMPLETED, INSUFFICIENT_RESOURCES, OPERATOR_UNAVAILABLE, UNSUPPORTED, NAVIGATION_FAILED, CANCELLED };

struct optional_int {
    int32_t value;
    uint8_t engaged;
    uint8_t padding[3];
};

/* std::optional<std::string> (libc++): the string's 24 bytes, then the engaged flag. */
struct optional_string {
    unsigned char bytes[32];
};

EXPORT int synthesize_material(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized) __asm__(NAME_SYNTHESIZE);
EXPORT struct optional_int read_number(void *self, const void *task_name) __asm__(NAME_READ_NUMBER);
EXPORT bool run_task(void *self, const void *task_name, int retry_times) __asm__(NAME_RUN_TASK);
EXPORT void report_result(void *self, int result) __asm__(NAME_REPORT_RESULT);
EXPORT bool verify(const void *self, int message, const void *details) __asm__(NAME_VERIFY);
EXPORT struct optional_string recognize_material(void *self) __asm__(NAME_RECOGNIZE);
EXPORT int fake_run(int argc, char **argv);
EXPORT bool stationed_in_production_facility(const void *self, const void *oper) __asm__(NAME_STATIONED);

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

/* infrast::Oper as far as the label is concerned: what MaaCore's OCR of its label area gives after the filter. */
struct oper {
    const char *label;
};

#ifndef FAKE_NO_FACILITY_NUMBER
EXPORT struct libcxx_string read_facility_number(const void *oper) __asm__(NAME_READ_FACILITY);
#endif

static void read_string(const void *string, char *out, size_t out_size);

static struct {
    char labels[4096];
    bool scanned;      /* this plugin run's scan is done (MaaCore's cache lives as long as the run) */
    long reads;
    char kept[65536];
    char bad[4096];
} facility;

/* InfrastAbstractTask::stationed_in_production_facility: a non-empty reading that is not a dormitory (nor the workshop's
   own, which this model does not read) keeps the operator out. */
bool stationed_in_production_facility(const void *self, const void *oper)
{
    (void)self;
    const char *label = ((const struct oper *)oper)->label;
    char text[64];
#ifdef FAKE_NO_FACILITY_NUMBER
    snprintf(text, sizeof text, "%s", label);
#else
    struct libcxx_string reading = read_facility_number(oper);
    const unsigned char *bytes = reading.bytes;
    read_string(&reading, text, sizeof text);
    if (bytes[0] & 1u) {
        char *data;
        size_t allocated;
        memcpy(&data, bytes + 16, sizeof data);
        memcpy(&allocated, bytes, sizeof allocated);
        if (allocated != ((((strlen(label) + 1 + 15) & ~(size_t)15) + 64) | 1u)) {
            fprintf(stderr, "fake: a long string came back with another allocation\n");
            abort();
        }
        free(data); /* std::string's destructor */
    }
    ++facility.reads;
    size_t used = strlen(facility.kept);
    if (text[0] != '\0' && used + strlen(text) + 2 < sizeof facility.kept) {
        snprintf(facility.kept + used, sizeof facility.kept - used, "%s,", text);
    }
    used = strlen(facility.bad);
    if (text[0] != '\0' && strcmp(text, label) != 0 && used + strlen(text) + 2 < sizeof facility.bad) {
        snprintf(facility.bad + used, sizeof facility.bad - used, "%s,", text);
    }
#endif
    bool dorm = strcmp(text, "B104") == 0 || strcmp(text, "B204") == 0 || strcmp(text, "B304") == 0 || strcmp(text, "B401") == 0;
    return text[0] != '\0' && !dorm;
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

#ifndef FAKE_NO_FACILITY_NUMBER
/* The label's text as libc++ returns it: the short form when it fits, else (and with strings=spare) the long form in
   memory of its own, which the caller frees. */
struct libcxx_string read_facility_number(const void *oper)
{
    const char *label = ((const struct oper *)oper)->label;
    struct libcxx_string string;
    size_t size = strlen(label);
    memset(&string, 0, sizeof string);
    if (size <= 22 && !spare_strings) {
        string.bytes[0] = (unsigned char)(size << 1);
        memcpy(string.bytes + 1, label, size);
        return string;
    }
    size_t allocated = ((size + 1 + 15) & ~(size_t)15) + 64;
    char *data = malloc(allocated);
    if (data == NULL) {
        abort();
    }
    memcpy(data, label, size + 1);
    size_t first = allocated | 1u;
    memcpy(string.bytes, &first, sizeof first);
    memcpy(string.bytes + 8, &size, sizeof size);
    memcpy(string.bytes + 16, &data, sizeof data);
    return string;
}
#endif

/* The page ------------------------------------------------------------------------------------------------------ */

enum { T, A, B, C, A1, A2, X, MATERIALS };
static const char *const material_names[MATERIALS] = {"T", "A", "B", "C", "A1", "A2", "X"};
static const char *const material_ids[MATERIALS] = {"90001", "90002", "90003", "90004", "90005", "90006", "90007"};

enum screen { SCREEN_HOME, SCREEN_BASE, SCREEN_FACILITY, SCREEN_OTHER, SCREEN_RECIPE, SCREEN_LIST, SCREEN_MFG_FACILITY, SCREEN_MFG_PAGE, SCREEN_MFG_LIST, SCREEN_REWARD };
static const char *const screen_names[] = {"home", "base", "facility", "other", "recipe", "list", "mfg_facility", "mfg_page", "mfg_list", "reward"};
/* 双芯片: a factory's line and its products (MaaCore's record_factory_state keys), the chip classes. */
enum product { PRODUCT_GOLD, PRODUCT_RECORD, PRODUCT_SHARD, PRODUCT_CHIP, PRODUCT_NONE };
static const char *const product_keys[] = {"PureGold", "BattleRecord", "OriginiumShard", "Chip", "none"};
static const char *const product_restore[] = {"ChoosePureGoldTab", "ChooseBattleRecord", "ChooseOriginiumShardTab"};
#define ROLES 8
static const char *const role_names[ROLES] = {"Pioneer", "Warrior", "Tank", "Sniper", "Caster", "Medic", "Support", "Special"};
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
    int cost[MATERIALS];
    int money[MATERIALS];
    bool user_resource;
    char ocr[4][64];
    int ocr_failed[4];
    int cancel_after;
    int missed_slot_looks;
    bool exiting;
    enum screen screen;
    bool category_elite;
    int scroll;
    int swipes[MATERIALS];
    bool listed[MATERIALS];
    bool misread[MATERIALS];
    int tile_wrong;
    int tile_hidden;           /* looks for the workshop's tile that miss (it is off screen until a swipe) */
    bool base_fails;
    int late_reward;           /* the craft (counted from 1) whose 获得物资 screen comes after MaaCore gave up on it */
    enum product product;      /* what the factory's line makes */
    enum product popup;        /* the product of the 执行更改? dialog, PRODUCT_NONE when it is closed */
    int popup_role;
    int chosen;                /* the dialog's number */
    bool chip_tab;             /* the product list shows the chip tab (else 作战记录) */
    int goods;                 /* factory tile taps that only collect finished goods */
    int mfg_wrong;             /* factory tile taps that open another facility */
    bool no_chip_tab;
    bool short_role[ROLES];
    bool missing_role[ROLES];
    int plus_lost;             /* presses of + the game does not take */
    bool unreadable;
    int restore_fails;         /* MaaCore's restore chains that do nothing */
    int made[ROLES];
    int collected;
    int label_hidden;          /* looks for the 产品 label that miss after each 收取 */
    int label_misses;
    int changes;
    bool panel_open;           /* the workshop's 进驻信息 panel, remembered when the room is left */
    int info_lost;
    int clear_lost;
    int button_lost;
    int cleared;
    int stray_info;            /* taps at 进驻信息's place outside the workshop's facility view */
    int stray_clear;           /* taps at 清空's place without the panel open there (the top bar's 龙门币 count) */
    char stop_name[64];
    int stop_count;
    char visits[8192];
    char queue[64];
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
    return page.stationed && page.count[page.depth] * page.cost[current()] > page.morale;
}

/* InfrastProcessingTask::select_operator: keeps a stationed operator with full morale on the first pick, else
   stations a full-morale one from the list (the number starts again). False when the list has none. */
/* The plugin's scan of the operator list, once a run: the readings that do not keep an operator out are the spares. */
static void scan_operator_list(void)
{
    if (facility.labels[0] == '\0' || facility.scanned) {
        return;
    }
    facility.scanned = true;
    int spares = 0;
    if (strcmp(facility.labels, "all") == 0) {
        static const char alphabet[] = "BF0123456789";
        char text[8];
        for (int length = 0; length <= 5; ++length) {
            long total = 1;
            for (int place = 0; place < length; ++place) {
                total *= 12;
            }
            for (long number = 0; number < total; ++number) {
                long rest = number;
                for (int place = 0; place < length; ++place) {
                    text[place] = alphabet[rest % 12];
                    rest /= 12;
                }
                text[length] = '\0';
                struct oper oper = {text};
                spares += !stationed_in_production_facility(NULL, &oper);
            }
        }
    } else {
        char copy[sizeof facility.labels];
        snprintf(copy, sizeof copy, "%s", facility.labels);
        for (char *label = copy;;) {
            char *comma = strchr(label, ',');
            if (comma != NULL) {
                *comma = '\0';
            }
            struct oper oper = {label};
            spares += !stationed_in_production_facility(NULL, &oper);
            if (comma == NULL) {
                break;
            }
            label = comma + 1;
        }
    }
    page.spares = spares;
}

static bool select_operator(bool first_pick, bool *changed)
{
    *changed = false;
    scan_operator_list();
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
    int cost = units * page.cost[current()];
    if (!page.stationed) {
        page.no_operator += units;
    } else if (cost > page.morale) {
        page.overloaded += units;
        page.morale = 0;
    } else {
        page.morale -= cost;
    }
    char entry[32];
    if (units > 1) {
        snprintf(entry, sizeof entry, "%d:%sx%d,", page.depth, material_names[current()], units);
    } else {
        snprintf(entry, sizeof entry, "%d:%s,", page.depth, material_names[current()]);
    }
    append(page.unit_log, sizeof page.unit_log, entry);
    page.units += units;
    if (page.cancel_after > 0 && page.units >= page.cancel_after) {
        page.exiting = true; /* Stop pressed while this unit was being made */
    }
    reset_count();
    return true;
}

/* What reached the original, per task name. */
static struct {
    char name[64];
    int calls;
    int looks;
    int hits;
} calls[128];

static void account(const char *name, bool hit, int looks)
{
    for (size_t index = 0; index < sizeof calls / sizeof calls[0]; ++index) {
        if (calls[index].name[0] == '\0') {
            snprintf(calls[index].name, sizeof calls[index].name, "%s", name);
        }
        if (strcmp(calls[index].name, name) == 0) {
            ++calls[index].calls;
            calls[index].looks += looks;
            calls[index].hits += hit ? 1 : 0;
            return;
        }
    }
}

static bool just_return(const char *name)
{
    static const char *const names[] = {"MaaWebuiSynthesisLoaded", "MaaWebuiSynthesisFewest", "MaaWebuiStock@InfrastBegin", "MaaWebuiStockBaseSwipe", "MaaWebuiStockProcessButton", "MaaWebuiStockOpenList", "MaaWebuiStockCategoryBase", "MaaWebuiStockCategoryElite", "MaaWebuiStockCategorySkill", "MaaWebuiStockListSwipe", "MaaWebuiStockBaseSwipeLeft", "MaaWebuiStockChipCancel", "MaaWebuiStockMfgCollect", "MaaWebuiStockStationedInfo", "MaaWebuiStockClearRoom"};
    for (size_t index = 0; index < sizeof names / sizeof names[0]; ++index) {
        if (strcmp(name, names[index]) == 0) {
            return true;
        }
    }
    return is(name, "OpenOperatorList");
}

static void visit(enum screen screen)
{
    page.screen = screen;
    append(page.visits, sizeof page.visits, screen_names[screen]);
    append(page.visits, sizeof page.visits, ",");
}

static int role_of(const char *name)
{
    for (int role = 0; role < ROLES; ++role) {
        if (strcmp(name, role_names[role]) == 0) {
            return role;
        }
    }
    return -1;
}

/* The product the page shows: the dialog's while it is open. */
static enum product shown_product(void)
{
    return page.popup != PRODUCT_NONE ? page.popup : page.product;
}

/* 双芯片: the web UI's factory tasks and MaaCore's own that the hook uses; -1 when the name is none of them. */
static int factory_task(const char *name)
{
    bool in_page = page.screen == SCREEN_MFG_PAGE;
    bool in_list = page.screen == SCREEN_MFG_LIST;
    if (strcmp(name, "MaaWebuiStockBaseSwipeLeft") == 0) {
        return true;
    }
    if (strcmp(name, "MaaWebuiStockMfgTile") == 0) {
        if (page.screen != SCREEN_BASE) {
            return false;
        }
        if (page.goods > 0) {
            --page.goods; /* finished goods collected; the base view stays */
        } else if (page.mfg_wrong > 0) {
            --page.mfg_wrong;
            visit(SCREEN_OTHER);
        } else {
            visit(SCREEN_MFG_FACILITY);
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockMfgTileMini") == 0) {
        return false;
    }
    if (strcmp(name, "MaaWebuiStockMfgPage") == 0) {
        return in_page;
    }
    if (strncmp(name, "MaaWebuiStockMfgProduct", 23) == 0) {
        return in_page && strcmp(name + 23, product_keys[shown_product()]) == 0;
    }
    if (strcmp(name, "MaaWebuiStockChangePopup") == 0) {
        return in_page && page.popup != PRODUCT_NONE;
    }
    if (strcmp(name, "MaaWebuiStockChipCancel") == 0) {
        if (in_page) {
            page.popup = PRODUCT_NONE;
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockMfgCollect") == 0) {
        page.label_misses = page.label_hidden;
        page.collected += in_page;
        return true;
    }
    if (strncmp(name, "MaaWebuiStockDualchipSeen-", 26) == 0) {
        int role = role_of(name + 26);
        return role >= 0 && in_list && page.chip_tab && !page.missing_role[role];
    }
    if (strcmp(name, "ChooseProductList") == 0) {
        if (!in_page || page.popup != PRODUCT_NONE) {
            return false;
        }
        visit(SCREEN_MFG_LIST);
        page.chip_tab = false;
        return true;
    }
    if (strcmp(name, "ChooseChipTab") == 0) {
        if (!in_list || page.no_chip_tab) {
            return false;
        }
        page.chip_tab = true;
        return true;
    }
    if (strcmp(name, "ChooseChipTabSelected") == 0) {
        return in_list && page.chip_tab;
    }
    if (strncmp(name, "ChooseDualchip-", 15) == 0) {
        int role = role_of(name + 15);
        if (role < 0 || !in_list || !page.chip_tab || page.missing_role[role]) {
            return false;
        }
        if (!page.short_role[role]) { /* else the list stays: an ingredient is short */
            visit(SCREEN_MFG_PAGE);
            page.popup = PRODUCT_CHIP;
            page.popup_role = role;
            page.chosen = 1;
        }
        return true;
    }
    if (strcmp(name, "ClickProductIncrease") == 0) {
        if (!in_page || page.popup == PRODUCT_NONE) {
            return false;
        }
        if (page.plus_lost > 0) {
            --page.plus_lost;
        } else {
            ++page.chosen;
        }
        return true;
    }
    if (strcmp(name, "ConfirmProductChange") == 0) {
        if (!in_page || page.popup == PRODUCT_NONE) {
            return false;
        }
        page.product = page.popup;
        page.made[page.popup_role] += page.chosen;
        ++page.changes;
        page.popup = PRODUCT_NONE;
        return true;
    }
    for (int product = 0; product < 3; ++product) {
        if (strcmp(name, product_restore[product]) == 0) {
            /* MaaCore's chain: the tab or the card, the product, 最多, the check, the final confirmation */
            if (!in_list) {
                return false;
            }
            if (page.restore_fails > 0) {
                --page.restore_fails;
                return false;
            }
            page.product = (enum product)product;
            visit(SCREEN_MFG_PAGE);
            return true;
        }
    }
    if (strncmp(name, "VerifyProductChangedTo", 22) == 0) {
        return in_page && page.popup == PRODUCT_NONE && strcmp(name + 22, product_keys[page.product]) == 0;
    }
    return -1;
}

/* The web UI's navigation tasks (库存合成); -1 when the name is none of them. */
static int navigation_task(const char *name)
{
    if (strncmp(name, "MaaWebuiStock", 13) != 0) {
        return -1;
    }
    if (strcmp(name, "MaaWebuiStockNever") == 0) {
        return false;
    }
    if (strcmp(name, "MaaWebuiStockBaseView") == 0) {
        return page.screen == SCREEN_BASE;
    }
    if (strcmp(name, "MaaWebuiStockBack") == 0) {
        static const enum screen up[] = {SCREEN_HOME, SCREEN_HOME, SCREEN_BASE, SCREEN_BASE, SCREEN_FACILITY, SCREEN_RECIPE, SCREEN_BASE, SCREEN_MFG_FACILITY, SCREEN_MFG_PAGE};
        if (page.screen == SCREEN_HOME || page.screen == SCREEN_REWARD) {
            return false;
        }
        page.popup = PRODUCT_NONE;
        visit(up[page.screen]);
        return true;
    }
    if (strcmp(name, "MaaWebuiStock@InfrastBegin") == 0) {
        if (!page.base_fails && page.screen != SCREEN_REWARD) {
            visit(SCREEN_BASE);
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockReward") == 0) {
        if (page.screen != SCREEN_REWARD) {
            return false;
        }
        visit(SCREEN_RECIPE);
        return true;
    }
    if (strcmp(name, "MaaWebuiStockBaseSwipe") == 0) {
        return true;
    }
    if (strcmp(name, "MaaWebuiStockProcessingTile") == 0) {
        if (page.screen != SCREEN_BASE) {
            return false;
        }
        if (page.tile_hidden > 0) {
            --page.tile_hidden;
            return false;
        }
        if (page.tile_wrong > 0) {
            --page.tile_wrong;
            visit(SCREEN_OTHER);
        } else {
            visit(SCREEN_FACILITY);
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockWorkshopFlag") == 0) {
        return page.screen == SCREEN_FACILITY || page.screen == SCREEN_RECIPE;
    }
    if (strcmp(name, "MaaWebuiStockRecipePage") == 0) {
        return page.screen == SCREEN_RECIPE;
    }
    if (strcmp(name, "MaaWebuiStockProcessButton") == 0) {
        if (page.screen == SCREEN_MFG_FACILITY) {
            visit(SCREEN_MFG_PAGE);
            page.popup = PRODUCT_NONE;
        }
        if (page.screen == SCREEN_FACILITY && page.button_lost > 0) {
            --page.button_lost;
        } else if (page.screen == SCREEN_FACILITY && page.panel_open) {
            page.panel_open = false; /* the first tap only closes the panel */
        } else if (page.screen == SCREEN_FACILITY) {
            visit(SCREEN_RECIPE);
            page.depth = 0;
            page.pages[0] = -1;
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockNoOperator") == 0) {
        return page.screen == SCREEN_RECIPE && !page.stationed;
    }
    if (strcmp(name, "MaaWebuiStockStationedInfo") == 0) {
        if (page.screen != SCREEN_FACILITY) {
            ++page.stray_info;
        } else if (page.info_lost > 0) {
            --page.info_lost;
        } else {
            page.panel_open = !page.panel_open;
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockClearRoom") == 0) {
        if (page.screen != SCREEN_FACILITY || !page.panel_open) {
            ++page.stray_clear;
        } else if (page.clear_lost > 0) {
            --page.clear_lost;
        } else {
            page.stationed = false; /* whatever the morale; no confirmation */
            ++page.cleared;
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockOpenList") == 0) {
        if (page.screen == SCREEN_RECIPE) {
            visit(SCREEN_LIST); /* on the category and at the position it was left */
        }
        return true;
    }
    if (strncmp(name, "MaaWebuiStockCategory", 21) == 0) {
        bool elite = strcmp(name, "MaaWebuiStockCategoryElite") == 0;
        if (page.screen == SCREEN_LIST && elite != page.category_elite) {
            page.category_elite = elite; /* another category starts at its top */
            page.scroll = 0;
        }
        return true;
    }
    if (strcmp(name, "MaaWebuiStockListSwipe") == 0) {
        if (page.screen == SCREEN_LIST) {
            ++page.scroll;
        }
        return true;
    }
    if (strncmp(name, "MaaWebuiStockFind", 17) == 0) {
        for (int material = 0; material < MATERIALS; ++material) {
            if (strcmp(name + 17, material_ids[material]) == 0) {
                if (page.screen != SCREEN_LIST || !page.category_elite || !page.listed[material] || page.swipes[material] < 0 || page.scroll < page.swipes[material]) {
                    return false;
                }
                visit(SCREEN_RECIPE);
                page.depth = 0;
                page.pages[0] = material;
                reset_count();
                return true;
            }
        }
    }
    append(page.unknown, sizeof page.unknown, name);
    append(page.unknown, sizeof page.unknown, "|");
    return false;
}

static bool page_task(const char *name);

bool run_task(void *self, const void *task_name, int retry_times)
{
    (void)self;
    char name[128];
    read_string(task_name, name, sizeof name);
    if (page.stop_name[0] != '\0' && strcmp(name, page.stop_name) == 0 && --page.stop_count == 0) {
        page.exiting = true; /* Stop pressed while this task is asked for */
    }
    bool web_task = strncmp(name, "MaaWebuiSynthesis", 17) == 0 || strncmp(name, "MaaWebuiStock", 13) == 0;
    if (web_task && !page.user_resource) {
        account(name, false, 0); /* ProcessTask: an unknown task answers false before anything else */
        return false;
    }
    if (page.exiting) {
        account(name, true, 0);
        return true; /* ProcessTask: need_exit() is NodeStatus::Interrupted, which run() returns as true */
    }
    if (strcmp(name, "ChooseProductList") == 0 && page.label_misses > 0) {
        if (retry_times + 1 <= page.label_misses) {
            page.label_misses -= retry_times + 1;
            account(name, false, retry_times + 1);
            return false;
        }
        page.label_misses = 0;
    }
    int navigation = factory_task(name);
    if (navigation < 0) {
        navigation = navigation_task(name);
    }
    bool hit = navigation >= 0 ? navigation != 0 : page_task(name);
    account(name, hit, just_return(name) ? 0 : hit ? 1 : retry_times + 1);
    return hit;
}

static bool page_task(const char *name)
{
    if (strcmp(name, "MaaWebuiSynthesisLoaded") == 0) {
        return true;
    }
    if (strcmp(name, "MaaWebuiSynthesisFewest") == 0) {
        reset_count();
        return true;
    }
    if (is(name, "Workshop")) {
        return page.screen == SCREEN_RECIPE;
    }
    if (is(name, "OpenOperatorList") || is(name, "ReturnFromOperatorList")) {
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
        bool crafted = craft();
        if (crafted && page.late_reward > 0 && --page.late_reward == 0) {
            visit(SCREEN_REWARD);
            return false;
        }
        return crafted;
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

static const char *const reading_names[4] = {"MaaWebuiSynthesisCount", "MaaWebuiSynthesisMoraleCost", "MaaWebuiSynthesisMoneyCost", "MaaWebuiSynthesisMorale"};
static int reads[4];

/* A reading of the page, possibly made to fail (ocr_* arguments). */
static struct optional_int page_reading(int which)
{
    struct optional_int number = {0, 0, {0, 0, 0}};
    int count = page.count[page.depth];
    int value;
    switch (which) {
    case 0:
        value = count;
        break;
    case 1:
        value = page.stationed ? count * page.cost[current()] : 0;
        break;
    case 2:
        value = count * page.money[current()];
        break;
    default:
        if (!page.stationed) {
            return number;
        }
        value = page.morale;
        break;
    }
    const char *mode = page.ocr[which];
    bool in_scope = which == 3 || count > 1;
    bool fails = strncmp(mode, "all_", 4) == 0 || (strncmp(mode, "raised_", 7) == 0 && in_scope) || (strncmp(mode, "once_", 5) == 0 && in_scope && page.ocr_failed[which] == 0);
    if (fails) {
        ++page.ocr_failed[which];
        const char *kind = strchr(mode, '_') + 1;
        if (strcmp(kind, "none") == 0 || (strcmp(kind, "drop") == 0 && value < 10)) {
            return number;
        }
        value = strcmp(kind, "wrong") == 0 ? value - value % 10 + (value % 10 + 5) % 10 : value / 10;
    }
    number.value = value;
    number.engaged = 1;
    return number;
}

struct optional_int read_number(void *self, const void *task_name)
{
    (void)self;
    struct optional_int number = {0, 0, {0, 0, 0}};
    char name[128];
    read_string(task_name, name, sizeof name);
    for (int which = 0; which < 4; ++which) {
        if (strcmp(name, reading_names[which]) == 0) {
            if (!page.user_resource) {
                fprintf(stderr, "fake: read_number(%s) with the task unknown: MaaCore would crash here\n", name);
                abort();
            }
            ++reads[which];
            return page_reading(which);
        }
    }
    if (strcmp(name, "MaaWebuiStockChipCount") == 0) {
        if (!page.user_resource) {
            fprintf(stderr, "fake: read_number(%s) with the task unknown: MaaCore would crash here\n", name);
            abort();
        }
        if (page.screen == SCREEN_MFG_PAGE && page.popup != PRODUCT_NONE && !page.unreadable) {
            number.value = page.chosen;
            number.engaged = 1;
        }
        return number;
    }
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

/* The material of the recipe page shown, as MaaCore's template match finds it; none on any other screen, on an empty
   recipe page, or after Stop (MaaCore's screenshot is then the last one, which these tests do not model). */
struct optional_string recognize_material(void *self)
{
    (void)self;
    struct optional_string value;
    memset(&value, 0, sizeof value);
    if (page.exiting || page.screen != SCREEN_RECIPE || page.pages[page.depth] < 0) {
        return value;
    }
    int material = page.pages[page.depth];
    if (page.misread[material]) {
        material = (material + 1) % MATERIALS;
    }
    struct libcxx_string id = make_string(material_ids[material]);
    memcpy(value.bytes, id.bytes, sizeof id.bytes);
    value.bytes[24] = 1;
    return value;
}

static bool recognized(void *self, char *id)
{
    struct optional_string value = recognize_material(self);
    if (value.bytes[24] != 1) {
        return false;
    }
    read_string(value.bytes, id, 16);
    return true;
}

/* MaterialSynthesisTaskPlugin::verify: the entry task's SubTaskStart only. */
#define MESSAGE_SUBTASK_START 10001
#define DETAILS_BEGIN ((const void *)"MiniGame@MaterialSynthesis@Begin")
bool verify(const void *self, int message, const void *details)
{
    (void)self;
    return message == MESSAGE_SUBTASK_START && details == DETAILS_BEGIN;
}

/* The plugin's vtable entry: a data relocation against the exported name, which the dynamic linker binds to the
   preloaded definition, as for the real plugin's vtable. */
static bool (*const plugin_vtable[])(const void *, int, const void *) = {verify};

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
    char material[16];
    if (!recognized(self, material)) {
        return UNSUPPORTED;
    }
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
        char now[16];
        bool same = recognized(self, now) && strcmp(now, material) == 0;
        struct optional_int count = read_number(self, &required);
        if (!same || !count.engaged || count.value <= 0) {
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
                char parent[16];
                if (!recognized(self, parent) || strcmp(parent, material) != 0) {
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
        page.cost[material] = 1;
        page.listed[material] = true;
    }
    page.screen = SCREEN_RECIPE;
    page.popup = PRODUCT_NONE;
    int opened = T;
    page.user_resource = true;
    for (int which = 0; which < 4; ++which) {
        snprintf(page.ocr[which], sizeof page.ocr[which], "ok_");
    }
    page.required = 3;
    page.arrow = true;
    page.spares = 1000;
    page.per_operator = 1000;
    int morale = -1;
    for (int index = 0; index < argc; ++index) {
        char key[64];
        char value[64];
        if (strncmp(argv[index], "labels=", 7) == 0) {
            snprintf(facility.labels, sizeof facility.labels, "%s", argv[index] + 7);
            continue;
        }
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
        } else if (strcmp(key, "user_resource") == 0) {
            page.user_resource = number != 0;
        } else if (strncmp(key, "ocr_", 4) == 0) {
            static const char *const keys[4] = {"ocr_count", "ocr_cost", "ocr_money", "ocr_morale"};
            known = false;
            for (int which = 0; which < 4; ++which) {
                if (strcmp(key, keys[which]) == 0 && strchr(value, '_') != NULL) {
                    snprintf(page.ocr[which], sizeof page.ocr[which], "%s", value);
                    known = true;
                }
            }
        } else if (strcmp(key, "miss_slot") == 0) {
            page.missed_slot_looks = number;
        } else if (strcmp(key, "strings") == 0) {
            spare_strings = strcmp(value, "spare") == 0;
        } else if (strcmp(key, "queue") == 0) {
            snprintf(page.queue, sizeof page.queue, "%s", value);
        } else if (strcmp(key, "screen") == 0) {
            known = false;
            for (size_t screen = 0; screen < sizeof screen_names / sizeof screen_names[0]; ++screen) {
                if (strcmp(value, screen_names[screen]) == 0) {
                    page.screen = (enum screen)screen;
                    known = true;
                }
            }
        } else if (strcmp(key, "opened") == 0) {
            opened = strcmp(value, "none") == 0 ? -1 : T;
        } else if (strcmp(key, "tile_wrong") == 0) {
            page.tile_wrong = number;
        } else if (strcmp(key, "base_fails") == 0) {
            page.base_fails = number != 0;
        } else if (strcmp(key, "label_hidden") == 0) {
            page.label_hidden = number;
        } else if (strcmp(key, "late_reward") == 0) {
            page.late_reward = number;
        } else if (strcmp(key, "product") == 0) {
            known = false;
            for (int product = 0; product <= PRODUCT_NONE; ++product) {
                if (strcmp(value, product_keys[product]) == 0) {
                    page.product = (enum product)product;
                    known = true;
                }
            }
        } else if (strcmp(key, "panel") == 0) {
            page.panel_open = number != 0;
        } else if (strcmp(key, "info_lost") == 0) {
            page.info_lost = number;
        } else if (strcmp(key, "clear_lost") == 0) {
            page.clear_lost = number;
        } else if (strcmp(key, "button_lost") == 0) {
            page.button_lost = number;
        } else if (strcmp(key, "tile_hidden") == 0) {
            page.tile_hidden = number;
        } else if (strcmp(key, "goods") == 0) {
            page.goods = number;
        } else if (strcmp(key, "mfg_wrong") == 0) {
            page.mfg_wrong = number;
        } else if (strcmp(key, "no_chip_tab") == 0) {
            page.no_chip_tab = number != 0;
        } else if (strcmp(key, "plus_lost") == 0) {
            page.plus_lost = number;
        } else if (strcmp(key, "unreadable") == 0) {
            page.unreadable = number != 0;
        } else if (strcmp(key, "restore_fails") == 0) {
            page.restore_fails = number;
        } else if (strncmp(key, "short_", 6) == 0 && role_of(key + 6) >= 0) {
            page.short_role[role_of(key + 6)] = number != 0;
        } else if (strncmp(key, "missing_", 8) == 0 && role_of(key + 8) >= 0) {
            page.missing_role[role_of(key + 8)] = number != 0;
        } else if (strcmp(key, "stop_at") == 0) {
            char *colon = strrchr(value, ':');
            known = colon != NULL;
            if (known) {
                *colon = '\0';
                snprintf(page.stop_name, sizeof page.stop_name, "%s", value);
                page.stop_count = atoi(colon + 1);
            }
        } else {
            known = false;
            for (int material = 0; material < MATERIALS; ++material) {
                char need[16];
                char craft_key[16];
                char cost[16];
                char money[16];
                snprintf(need, sizeof need, "need_%s", material_names[material]);
                snprintf(craft_key, sizeof craft_key, "craft_%s", material_names[material]);
                snprintf(cost, sizeof cost, "cost_%s", material_names[material]);
                snprintf(money, sizeof money, "money_%s", material_names[material]);
                char swipes[16];
                char listed[16];
                char misread[16];
                snprintf(swipes, sizeof swipes, "swipes_%s", material_names[material]);
                snprintf(listed, sizeof listed, "list_%s", material_names[material]);
                snprintf(misread, sizeof misread, "misread_%s", material_names[material]);
                if (strcmp(key, swipes) == 0) {
                    page.swipes[material] = number;
                    known = true;
                } else if (strcmp(key, listed) == 0) {
                    page.listed[material] = number != 0;
                    known = true;
                } else if (strcmp(key, misread) == 0) {
                    page.misread[material] = number != 0;
                    known = true;
                }
                if (strcmp(key, cost) == 0) {
                    page.cost[material] = number;
                    known = true;
                } else if (strcmp(key, money) == 0) {
                    page.money[material] = number;
                    known = true;
                }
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
    page.pages[0] = opened;
    page.depth = 0;
    if (opened >= 0) {
        reset_count();
    }
}

/* MaterialSynthesisTaskPlugin::_run: on the workshop page, 64 operations, depth 0, report unless stopped. */
static int plugin_run(void *self)
{
    char material_stack[64] = {0};
    char processing_task[64] = {0};
    static bool initialized; /* the plugin's own flag; per run in MaaCore, shared here to keep it simple */
    facility.scanned = false; /* the operator cache is per run too */
    struct libcxx_string workshop = make_string(PREFIX "Workshop");
    int budget = 64;
    int result;
    if (page.exiting) {
        return CANCELLED;
    }
    if (!run_task(self, &workshop, 5)) {
        result = NAVIGATION_FAILED;
    } else {
        initialized = false;
        result = synthesize_material(self, 0, material_stack, &budget, processing_task, &initialized);
    }
    if (result != CANCELLED && !page.exiting) {
        report_result(self, result);
    }
    printf("budget=%d\n", budget);
    return result;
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

    /* One plugin object per task, as each Custom task and the OperProgress task have their own. */
    static char objects[64][64];
    char results[256] = "";
    int result = COMPLETED;
    const char *queue = page.queue[0] != '\0' ? page.queue : "o";
    for (size_t index = 0; queue[index] != '\0' && index < sizeof objects / sizeof objects[0]; ++index) {
        void *object = objects[index];
        if (queue[index] == 'c') {
            /* CustomTask: the plugin's verify for each callback of the ProcessTask; true for the entry task's start. */
            bool run = false;
            run |= plugin_vtable[0](object, MESSAGE_SUBTASK_START - 1, DETAILS_BEGIN);
            if (plugin_vtable[0](object, MESSAGE_SUBTASK_START, DETAILS_BEGIN)) {
                run = true;
                result = plugin_run(object);
            }
            run |= plugin_vtable[0](object, MESSAGE_SUBTASK_START + 1, DETAILS_BEGIN);
            if (!run) {
                result = -1;
            }
        } else {
            result = plugin_run(object);
        }
        char entry[16];
        snprintf(entry, sizeof entry, "%d,", result);
        append(results, sizeof results, entry);
    }
    (void)self;
    (void)material_stack;
    (void)processing_task;
    printf("result=%d\n", result);
    printf("results=%s\n", results);
    printf("screen=%s\n", screen_names[page.screen]);
    printf("visits=%s\n", page.visits);
    printf("product=%s\n", product_keys[page.product]);
    printf("changes=%d\n", page.changes);
    printf("collected=%d\n", page.collected);
    printf("panel=%s\n", page.panel_open ? "open" : "closed");
    printf("stationed=%d\n", page.stationed ? 1 : 0);
    printf("cleared=%d\n", page.cleared);
    printf("stray=%d,%d\n", page.stray_info, page.stray_clear);
    printf("facility_kept=%s\n", facility.kept);
    printf("facility_bad=%s\n", facility.bad);
    printf("facility_reads=%ld\n", facility.reads);
    printf("made=");
    for (int role = 0; role < ROLES; ++role) {
        if (page.made[role] > 0) {
            printf("%s:%d,", role_names[role], page.made[role]);
        }
    }
    printf("\n");
    for (int material = 0; material < MATERIALS; ++material) {
        printf("%s=%d,-%d,+%d\n", material_names[material], page.stock[material], page.consumed[material], page.produced[material]);
    }
    printf("units=%s\n", page.unit_log);
    printf("numbers=%s\n", page.numbers);
    printf("operator_changes=%d\n", page.operator_changes);
    printf("overloaded=%d\n", page.overloaded);
    printf("no_operator=%d\n", page.no_operator);
    printf("unknown=%s\n", page.unknown);
    for (size_t index = 0; index < sizeof calls / sizeof calls[0] && calls[index].name[0] != '\0'; ++index) {
        printf("call %s %d %d %d\n", calls[index].name, calls[index].calls, calls[index].looks, calls[index].hits);
    }
    for (int which = 0; which < 4; ++which) {
        printf("read %s %d\n", reading_names[which], reads[which]);
    }
    fflush(stdout);
    return 0;
}
