/*
 * 库存合成 (stock crafting, DESIGN 7.2): the part of the preloaded hook that runs a plan of items sent by the web UI,
 * in place of the one material MaaCore's material synthesis plugin would craft. Built with synthesis_count.c into
 * one shared object (see synthesis_hook.h).
 *
 * The web UI renders each 库存合成 task as a Depot task followed by a Custom task with MiniGame@MaterialSynthesis@Begin,
 * and tells which of those Custom runs are its own: MAA_WEBUI_STOCK_RUNS=1,3 counts the Custom runs of that entry in
 * the process, as the plugin's verify answers true exactly once for each (OperProgress runs the plugin without verify,
 * so it is never counted). Plugin runs that are not ours stay MaaCore's own (or count mode's).
 *
 * One of our runs:
 *   - the plugin's first workshop check answers true without looking; synthesize_material at depth 0 runs the plan;
 *   - after about 1 s it prints `asking for plan K` and waits up to 15 s for MAA_WEBUI_STOCK_PLANS/K.plan, which the web
 *     UI writes when it has a depot scan of this run (else it answers `none`). The file is parsed strictly;
 *   - each want in the plan's order: need = target - stock at its turn (skipped when <= 0, at most 999); the item's
 *     recipe is opened (enter_workshop, open_item) and must be recognised as the item; then the count logic of
 *     synthesis_count.c crafts `need` units, ingredients on the way, with a fresh run state, the full operation budget
 *     and the plugin's operator cache and flag, which stay across items;
 *   - every craft seen through at any depth changes the stock: the item + n, each ingredient - n * its amount;
 *   - an item that completes, or whose ingredients run short, is followed by the next; no workshop operator with full
 *     morale ends the plan as planned; a page that is not recognised (twice in a row) ends it as failed; Stop ends it;
 *   - after the workshop's items (any end but Stop; not when none was below its target, not in dry mode) the operator
 *     is taken out of the workshop, whatever their morale (vacate_workshop): the game's 干员休整, which the base shift
 *     presses, moves only operators who are not in a work facility. It never changes the plan's result;
 *   - then the dual chips (kind dualchip) in a factory (dual_chip.c), also after the planned end for lack of workshop
 *     operators, never after a failed end or Stop.
 * After Stop every original run_task answers true without acting; each loop here asks a task that can never match
 * (stopped) and ends on it. MAA_WEBUI_STOCK_DRY=1 (never set by the web UI) opens and recognises every want, whatever
 * the stock, and crafts nothing.
 *
 * Plan file (text, UTF-8):
 *   maa-webui stock plan 1
 *   item <id> <stock> <kind> <name>        every item the recipes reach; kind gold, purple, skill, dualchip or other
 *   recipe <id> <ingredient>:<amount> ...  1 to 4 ingredients, after their item lines
 *   want <id> <target>                     in the order to craft; the item's kind tells the workshop's category; a
 *                                          dualchip needs a recipe of its 芯片组 and 32001 (芯片助剂)
 *   end
 * or `none` alone between the first and the last line: nothing is crafted.
 */

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "synthesis_hook.h"

#define PLANS_VARIABLE "MAA_WEBUI_STOCK_PLANS"
#define RUNS_VARIABLE "MAA_WEBUI_STOCK_RUNS"
#define DRY_VARIABLE "MAA_WEBUI_STOCK_DRY"
/* For the tests only: "<settle ms>,<plan ms>" instead of 1000,15000, optionally ",<factory ms a unit>,<factory margin ms>"
   instead of 1000,3000. */
#define WAITS_VARIABLE "MAA_WEBUI_STOCK_WAITS"

#define PLAN_HEADER "maa-webui stock plan 1"
#define PLAN_BYTES_MAX 65536
#define RUNS_MAX 16
#define ITEMS_MAX 160
#define WANTS_MAX 64
#define INGREDIENTS_MAX 4
#define ID_MAX 16
#define NAME_MAX_BYTES 64
#define TARGET_MAX 9999
#define STOCK_MAX 99999999L
#define NEED_MAX 999
/* Swipes of the workshop's list before it is searched once more from the top: 290 to 330 px each on the device, and
   11 to 12 go from the top of 精英材料 to its end. Its end is not detected (the hook cannot compare screens). */
#define SWIPES_MAX 16
/* Items in a row whose page was not recognised before the plan ends as failed. */
#define NAVIGATION_FAILURES_MAX 2
/* Tries of 清空 when the workshop's operator is taken out at the end (a tap can be lost), and taps of the bottom left
   button to get from the facility view back to a recipe page (the first one only closes the panel). */
#define CLEAR_TRIES 3
#define RETURN_TAPS 3
#define CATALYST_ID "32001"
#define CHIP_CLASSES_MAX 8

/* The web UI's tasks (native/synthesis_tasks.json and the per-item tasks it adds, loaded as maa-cli's user resource). */
#define TASK_LOADED "MaaWebuiSynthesisLoaded"
#define TASK_NEVER "MaaWebuiStockNever"
#define TASK_RECIPE_PAGE "MaaWebuiStockRecipePage"
#define TASK_WORKSHOP_FLAG "MaaWebuiStockWorkshopFlag"
#define TASK_TO_BASE "MaaWebuiStock@InfrastBegin"
#define TASK_BASE_VIEW "MaaWebuiStockBaseView"
#define TASK_BACK "MaaWebuiStockBack"
#define TASK_REWARD "MaaWebuiStockReward"
#define TASK_BASE_SWIPE "MaaWebuiStockBaseSwipe"
#define TASK_PROCESSING_TILE "MaaWebuiStockProcessingTile"
#define TASK_PROCESS_BUTTON "MaaWebuiStockProcessButton"
#define TASK_NO_OPERATOR "MaaWebuiStockNoOperator"
#define TASK_STATIONED_INFO "MaaWebuiStockStationedInfo"
#define TASK_CLEAR_ROOM "MaaWebuiStockClearRoom"
#define TASK_OPEN_LIST "MaaWebuiStockOpenList"
#define TASK_CATEGORY_TOP "MaaWebuiStockCategoryBase"
#define TASK_CATEGORY_ELITE "MaaWebuiStockCategoryElite"
#define TASK_CATEGORY_SKILL "MaaWebuiStockCategorySkill"
#define TASK_LIST_SWIPE "MaaWebuiStockListSwipe"
#define TASK_FIND_PREFIX "MaaWebuiStockFind"

/* Settings ------------------------------------------------------------------------------------------------------ */

static struct {
    bool read;
    bool set;     /* PLANS_VARIABLE is set: this process has runs of 库存合成 */
    bool valid;   /* and the settings make sense */
    char problem[160];
    char dir[1024];
    int runs[RUNS_MAX];
    int run_count;
    bool dry;
    int settle_ms;
    int plan_ms;
    int unit_ms;
    int margin_ms;
} config;

static bool parse_number(const char *text, size_t length, long most, long *value)
{
    if (length == 0 || length > 9) {
        return false;
    }
    long number = 0;
    for (size_t index = 0; index < length; ++index) {
        if (text[index] < '0' || text[index] > '9') {
            return false;
        }
        number = number * 10 + (text[index] - '0');
    }
    if (number > most) {
        return false;
    }
    *value = number;
    return true;
}

static void read_config(void)
{
    if (config.read) {
        return;
    }
    config.read = true;
    config.settle_ms = 1000;
    config.plan_ms = 15000;
    config.unit_ms = 1000;
    config.margin_ms = 3000;
    const char *dir = getenv(PLANS_VARIABLE);
    if (dir == NULL) {
        return;
    }
    config.set = true;
    const char *dry = getenv(DRY_VARIABLE);
    config.dry = dry != NULL && strcmp(dry, "1") == 0;
    if (dir[0] != '/' || strlen(dir) >= sizeof config.dir - 32) {
        snprintf(config.problem, sizeof config.problem, "%s is not an absolute path", PLANS_VARIABLE);
        return;
    }
    snprintf(config.dir, sizeof config.dir, "%s", dir);
    const char *runs = getenv(RUNS_VARIABLE);
    for (const char *cursor = runs; cursor != NULL && *cursor != '\0';) {
        const char *comma = strchr(cursor, ',');
        size_t length = comma != NULL ? (size_t)(comma - cursor) : strlen(cursor);
        long number = 0;
        if (config.run_count >= RUNS_MAX || !parse_number(cursor, length, 999, &number) || number < 1) {
            config.run_count = 0;
            break;
        }
        config.runs[config.run_count++] = (int)number;
        cursor = comma != NULL ? comma + 1 : cursor + length;
        if (comma != NULL && *cursor == '\0') {
            config.run_count = 0; /* a trailing comma */
            break;
        }
    }
    if (config.run_count == 0) {
        snprintf(config.problem, sizeof config.problem, "%s is not a list of run numbers like 1,3", RUNS_VARIABLE);
        return;
    }
    const char *waits = getenv(WAITS_VARIABLE);
    if (waits != NULL) {
        long values[4] = {config.settle_ms, config.plan_ms, config.unit_ms, config.margin_ms};
        const char *cursor = waits;
        int count = 0;
        while (count < 4) {
            const char *comma = strchr(cursor, ',');
            size_t length = comma != NULL ? (size_t)(comma - cursor) : strlen(cursor);
            if (!parse_number(cursor, length, 600000, &values[count])) {
                break;
            }
            ++count;
            if (comma == NULL) {
                break;
            }
            cursor = comma + 1;
        }
        if ((count != 2 && count != 4) || strchr(cursor, ',') != NULL) {
            snprintf(config.problem, sizeof config.problem, "%s is not <ms>,<ms> or <ms>,<ms>,<ms>,<ms>", WAITS_VARIABLE);
            return;
        }
        config.settle_ms = (int)values[0];
        config.plan_ms = (int)values[1];
        config.unit_ms = (int)values[2];
        config.margin_ms = (int)values[3];
    }
    config.valid = true;
}

/* Which plugin run is ours ------------------------------------------------------------------------------------ */

static struct {
    int counted;      /* Custom runs of the plugin's entry task so far (verify answered true) */
    void *pending;    /* the plugin object of our run, from verify to synthesize_material at depth 0 */
    int number;       /* its count */
    void *reporting;  /* the plugin object whose report_result is MaaCore's own, without count mode's lines */
    bool crafting;    /* an item of the plan is being crafted: its stock follows the crafts */
    const char *expected;
} state;

static bool ours(int number)
{
    if (!config.valid) {
        return true; /* settings that make no sense: every counted run is refused rather than run as MaaCore's own */
    }
    for (int index = 0; index < config.run_count; ++index) {
        if (config.runs[index] == number) {
            return true;
        }
    }
    return false;
}

void stock_counted(void *self)
{
    read_config();
    if (!config.set) {
        return;
    }
    ++state.counted;
    state.reporting = NULL;
    state.pending = ours(state.counted) ? self : NULL;
    state.number = state.counted;
}

bool stock_skips_check(void *self)
{
    return state.pending != NULL && state.pending == self;
}

bool stock_claims(void *self)
{
    return state.pending != NULL && state.pending == self;
}

bool stock_reports(void *self)
{
    if (state.reporting != NULL && state.reporting == self) {
        state.reporting = NULL;
        return true;
    }
    return false;
}

const char *stock_expected(void)
{
    return state.crafting ? state.expected : NULL;
}

/* The plan ------------------------------------------------------------------------------------------------------- */

struct ingredient {
    int item;
    int amount;
};

struct item {
    char id[ID_MAX];
    long stock;
    char kind[16];
    char name[NAME_MAX_BYTES];
    int ingredients;
    struct ingredient ingredient[INGREDIENTS_MAX];
    bool has_recipe;
};

struct want {
    int item;
    int target;
};

static struct {
    bool none;
    int items;
    struct item item[ITEMS_MAX];
    int wants;
    struct want want[WANTS_MAX];
} plan;

static int find_item(const char *id, size_t length)
{
    for (int index = 0; index < plan.items; ++index) {
        if (strlen(plan.item[index].id) == length && memcmp(plan.item[index].id, id, length) == 0) {
            return index;
        }
    }
    return -1;
}

void stock_crafted(const char *item, int units)
{
    if (!state.crafting || units <= 0) {
        return;
    }
    int index = find_item(item, strlen(item));
    if (index < 0) {
        say("WARN", "crafted %d [%s], which the plan does not list; its stock is not followed", units, item[0] != '\0' ? item : "?");
        return;
    }
    struct item *made = &plan.item[index];
    made->stock = made->stock + units > STOCK_MAX ? STOCK_MAX : made->stock + units;
    for (int ingredient = 0; ingredient < made->ingredients; ++ingredient) {
        struct item *used = &plan.item[made->ingredient[ingredient].item];
        used->stock -= (long)units * made->ingredient[ingredient].amount;
        if (used->stock < 0) {
            used->stock = 0;
        }
    }
}

/* A token of the line at `*cursor` (up to the next space or the end), moved past it and one space. */
static bool next_token(const char **cursor, const char *end, const char **token, size_t *length)
{
    const char *start = *cursor;
    const char *stop = start;
    while (stop < end && *stop != ' ') {
        ++stop;
    }
    if (stop == start) {
        return false;
    }
    *token = start;
    *length = (size_t)(stop - start);
    *cursor = stop < end ? stop + 1 : stop;
    return true;
}

static bool is_id(const char *token, size_t length)
{
    if (length == 0 || length >= ID_MAX) {
        return false;
    }
    for (size_t index = 0; index < length; ++index) {
        char c = token[index];
        if (!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || c == '_')) {
            return false;
        }
    }
    return true;
}

static bool is_kind(const char *token, size_t length)
{
    static const char *const kinds[] = {"gold", "purple", "skill", "dualchip", "other"};
    for (size_t index = 0; index < sizeof kinds / sizeof kinds[0]; ++index) {
        if (strlen(kinds[index]) == length && memcmp(kinds[index], token, length) == 0) {
            return true;
        }
    }
    return false;
}

/* The category task of the workshop's list for an item kind, NULL when the item cannot be a want. */
static bool is_chip(const struct item *item)
{
    return strcmp(item->kind, "dualchip") == 0;
}

static const char *category_task(const char *kind)
{
    if (strcmp(kind, "gold") == 0 || strcmp(kind, "purple") == 0) {
        return TASK_CATEGORY_ELITE;
    }
    if (strcmp(kind, "skill") == 0) {
        return TASK_CATEGORY_SKILL;
    }
    return NULL;
}

static const char *parse_line(const char *line, const char *end, bool *done)
{
    const char *cursor = line;
    const char *word;
    size_t length;
    if (!next_token(&cursor, end, &word, &length)) {
        return "an empty line";
    }
    if (length == 3 && memcmp(word, "end", 3) == 0) {
        if (cursor != end) {
            return "text after end";
        }
        *done = true;
        return NULL;
    }
    if (length == 4 && memcmp(word, "none", 4) == 0) {
        if (cursor != end || plan.items > 0 || plan.none) {
            return "none must be the only line of the plan";
        }
        plan.none = true;
        return NULL;
    }
    if (plan.none) {
        return "a line after none";
    }
    const char *id;
    size_t id_length;
    if (!next_token(&cursor, end, &id, &id_length) || !is_id(id, id_length)) {
        return "an item id was expected";
    }
    if (length == 4 && memcmp(word, "item", 4) == 0) {
        const char *number;
        size_t number_length;
        const char *kind;
        size_t kind_length;
        long stock = 0;
        if (plan.wants > 0) {
            return "item lines come before the wants";
        }
        if (find_item(id, id_length) >= 0) {
            return "the item is listed twice";
        }
        if (plan.items >= ITEMS_MAX) {
            return "too many items";
        }
        if (!next_token(&cursor, end, &number, &number_length) || !parse_number(number, number_length, STOCK_MAX, &stock)) {
            return "the stock is not a whole number";
        }
        if (!next_token(&cursor, end, &kind, &kind_length) || !is_kind(kind, kind_length)) {
            return "the kind is not gold, purple, skill or other";
        }
        size_t name_length = (size_t)(end - cursor);
        if (name_length == 0 || name_length >= NAME_MAX_BYTES) {
            return "the name is empty or too long";
        }
        for (const char *c = cursor; c < end; ++c) {
            if ((unsigned char)*c < 0x20 || *c == 0x7f) {
                return "the name has a control character";
            }
        }
        struct item *item = &plan.item[plan.items++];
        memset(item, 0, sizeof *item);
        memcpy(item->id, id, id_length);
        item->stock = stock;
        memcpy(item->kind, kind, kind_length);
        memcpy(item->name, cursor, name_length);
        return NULL;
    }
    int index = find_item(id, id_length);
    if (index < 0) {
        return "the item has no item line before it";
    }
    if (length == 6 && memcmp(word, "recipe", 6) == 0) {
        struct item *item = &plan.item[index];
        if (item->has_recipe) {
            return "the item has two recipes";
        }
        if (plan.wants > 0) {
            return "recipe lines come before the wants";
        }
        const char *part;
        size_t part_length;
        while (next_token(&cursor, end, &part, &part_length)) {
            const char *colon = memchr(part, ':', part_length);
            long amount = 0;
            if (colon == NULL || item->ingredients >= INGREDIENTS_MAX) {
                return "an ingredient is not <id>:<amount>, or there are more than 4";
            }
            int used = find_item(part, (size_t)(colon - part));
            if (used < 0 || used == index) {
                return "an ingredient has no item line before it";
            }
            if (!parse_number(colon + 1, part_length - (size_t)(colon + 1 - part), 99, &amount) || amount < 1) {
                return "an ingredient amount is not from 1 to 99";
            }
            for (int other = 0; other < item->ingredients; ++other) {
                if (item->ingredient[other].item == used) {
                    return "an ingredient is listed twice";
                }
            }
            item->ingredient[item->ingredients++] = (struct ingredient){used, (int)amount};
        }
        if (cursor != end || item->ingredients == 0) {
            return "a recipe needs 1 to 4 ingredients, one space apart";
        }
        item->has_recipe = true;
        return NULL;
    }
    if (length == 4 && memcmp(word, "want", 4) == 0) {
        const char *number;
        size_t number_length;
        long target = 0;
        if (plan.wants >= WANTS_MAX) {
            return "too many wants";
        }
        if (!next_token(&cursor, end, &number, &number_length) || cursor != end || !parse_number(number, number_length, TARGET_MAX, &target) || target < 1) {
            return "the target is not a whole number from 1 to 9999";
        }
        const struct item *item = &plan.item[index];
        if (is_chip(item)) {
            bool catalyst = false;
            for (int part = 0; part < item->ingredients; ++part) {
                catalyst |= strcmp(plan.item[item->ingredient[part].item].id, CATALYST_ID) == 0;
            }
            if (dual_chip_role(item->id) == NULL || item->ingredients != 2 || !catalyst) {
                return "a dual chip must be one of the eight, with a recipe of its 芯片组 and 32001";
            }
        } else if (category_task(item->kind) == NULL || !item->has_recipe) {
            return "the item is not one the workshop's list offers (kind gold, purple or skill, with a recipe), nor a dual chip";
        }
        for (int other = 0; other < plan.wants; ++other) {
            if (plan.want[other].item == index) {
                return "the item is wanted twice";
            }
        }
        plan.want[plan.wants++] = (struct want){index, (int)target};
        return NULL;
    }
    return "unknown line";
}

/* Parses `text` into `plan`; NULL when it is a plan, else the reason, with `*line_number`. */
static const char *parse_plan(const char *text, size_t size, int *line_number)
{
    memset(&plan, 0, sizeof plan);
    *line_number = 1;
    const char *end = text + size;
    const char *line = text;
    const char *newline = memchr(line, '\n', size);
    if (newline == NULL || (size_t)(newline - line) != strlen(PLAN_HEADER) || memcmp(line, PLAN_HEADER, strlen(PLAN_HEADER)) != 0) {
        return "the first line is not \"" PLAN_HEADER "\"";
    }
    bool done = false;
    for (line = newline + 1; line < end; line = newline + 1) {
        ++*line_number;
        if (done) {
            return "lines after end";
        }
        newline = memchr(line, '\n', (size_t)(end - line));
        if (newline == NULL) {
            return "the last line has no line break";
        }
        if (memchr(line, '\r', (size_t)(newline - line)) != NULL || memchr(line, '\0', (size_t)(newline - line)) != NULL) {
            return "a carriage return or NUL in the line";
        }
        const char *problem = parse_line(line, newline, &done);
        if (problem != NULL) {
            return problem;
        }
    }
    if (!done) {
        return "the plan does not end with \"end\" (cut off?)";
    }
    if (!plan.none && plan.wants == 0) {
        return "no want";
    }
    return NULL;
}

/* Waiting -------------------------------------------------------------------------------------------------------- */

/* Stop pressed: MaaCore's run_task answers true without looking for a task that otherwise never matches. */
static bool stopped(void *self)
{
    return core_task(self, TASK_NEVER, 0);
}

bool stock_stopped(void *self)
{
    return stopped(self);
}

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

void stock_pause_ms(long milliseconds)
{
    pause_ms(milliseconds);
}

long stock_factory_wait_ms(int units)
{
    return (long)units * config.unit_ms + config.margin_ms;
}

enum wait_outcome {
    WAIT_READ,
    WAIT_TIMEOUT,
    WAIT_STOPPED,
    WAIT_UNREADABLE,
};

/* Waits for <dir>/<number>.plan (written atomically by the web UI) up to config.plan_ms, asking about Stop once a
   second. The file's text goes to `buffer`. */
static enum wait_outcome wait_plan(void *self, int number, char *buffer, size_t *size)
{
    char path[sizeof config.dir + 32];
    snprintf(path, sizeof path, "%s/%d.plan", config.dir, number);
    struct timespec start;
    clock_gettime(CLOCK_MONOTONIC, &start);
    long next_check = 1000;
    for (;;) {
        int file = open(path, O_RDONLY | O_CLOEXEC);
        if (file >= 0) {
            size_t used = 0;
            ssize_t got;
            while (used <= PLAN_BYTES_MAX && (got = read(file, buffer + used, PLAN_BYTES_MAX + 1 - used)) > 0) {
                used += (size_t)got;
            }
            close(file);
            if (used > PLAN_BYTES_MAX) {
                return WAIT_UNREADABLE;
            }
            *size = used;
            return WAIT_READ;
        }
        long waited = elapsed_ms(&start);
        if (waited >= config.plan_ms) {
            return WAIT_TIMEOUT;
        }
        if (waited >= next_check) {
            next_check += 1000;
            if (stopped(self)) {
                return WAIT_STOPPED;
            }
        }
        pause_ms(100);
    }
}

/* Navigation ------------------------------------------------------------------------------------------------------ */

/* The base view, made sure of by looking at its 进驻总览 button. From inside a facility the back arrow goes one level
   up each time (the navigation bar's 基建 there stops at the facility's own view); from anywhere else (the main menu,
   a dialog) MaaCore's own InfrastBegin chain, which under this prefix ends on the base view without collecting. A
   获得物资 screen that came too late for the craft is closed first: nothing else here gets past it. */
static bool to_base(void *self)
{
    for (int step = 0; step < 6; ++step) {
        if (stopped(self)) {
            return false;
        }
        if (core_task(self, TASK_BASE_VIEW, 1)) {
            return true;
        }
        if (!core_task(self, TASK_BACK, 0) && !core_task(self, TASK_REWARD, 0)) {
            core_task(self, TASK_TO_BASE, 10);
        }
    }
    return core_task(self, TASK_BASE_VIEW, 1);
}

bool stock_to_base(void *self)
{
    return to_base(self);
}

/* The facility view of the workshop: its title flag without the recipe page's + button. */
static bool facility_view(void *self)
{
    return core_task(self, TASK_WORKSHOP_FLAG, 2) && !core_task(self, TASK_RECIPE_PAGE, 0);
}

/* To a recipe page of the workshop: the page shown when it is one (unless the last item failed), else the base view,
   swiped to the right, the workshop's tile found by MaaCore's templates (the view keeps whatever scroll it had, so never
   a fixed position), its facility view by the title flag, then the bottom left button. Another facility that opened is
   left at once with the back arrow, without a swipe or a tap inside. */
static bool enter_workshop(void *self, bool from_scratch)
{
    if (!from_scratch && core_task(self, TASK_RECIPE_PAGE, 1)) {
        return true;
    }
    for (int attempt = 0; attempt < 3; ++attempt) {
        if (!to_base(self)) {
            return false;
        }
        /* The base view keeps its scroll: look first, swipe to the right only when the tile is not there. */
        bool tapped = false;
        for (int swipe = 0; swipe < 3 && !tapped; ++swipe) {
            if (swipe > 0) {
                core_task(self, TASK_BASE_SWIPE, 0);
            }
            tapped = core_task(self, TASK_PROCESSING_TILE, 1);
        }
        if (!tapped) {
            continue;
        }
        if (facility_view(self)) {
            core_task(self, TASK_PROCESS_BUTTON, 0);
            if (core_task(self, TASK_RECIPE_PAGE, 3)) {
                return true;
            }
        } else if (!core_task(self, TASK_BASE_VIEW, 0)) {
            core_task(self, TASK_BACK, 1); /* not the workshop: out again */
        }
    }
    return false;
}

enum open_outcome {
    OPEN_DONE,
    OPEN_FAILED,
    OPEN_STOPPED,
};

/* Opens the item's recipe from a recipe page: the list (it opens on 基建材料), the item's category, its name in the
   list (an OCR task per item that taps its icon), swiping up when it is not on screen, then once more from the top.
   The recipe page must show and MaaCore must recognise the item there. `why` says what failed. */
static enum open_outcome open_item(void *self, const struct item *item, bool from_scratch, char *why, size_t why_size)
{
    if (!enter_workshop(self, from_scratch)) {
        snprintf(why, why_size, "the workshop's recipe page was not reached");
        return stopped(self) ? OPEN_STOPPED : OPEN_FAILED;
    }
    const char *category = category_task(item->kind);
    char find[sizeof TASK_FIND_PREFIX + ID_MAX];
    snprintf(find, sizeof find, "%s%s", TASK_FIND_PREFIX, item->id);
    core_task(self, TASK_OPEN_LIST, 0);
    bool found = false;
    for (int pass = 0; pass < 2 && !found; ++pass) {
        if (pass > 0) {
            core_task(self, TASK_CATEGORY_TOP, 0); /* another category and back: the list starts at its top again */
        }
        core_task(self, category, 0);
        for (int swipe = 0; !found; ++swipe) {
            if (stopped(self)) {
                return OPEN_STOPPED;
            }
            if (core_task(self, find, 0)) {
                found = true;
            } else if (swipe >= SWIPES_MAX) {
                break;
            } else {
                core_task(self, TASK_LIST_SWIPE, 0);
            }
        }
    }
    if (!found) {
        snprintf(why, why_size, "not found in the workshop's list");
        return OPEN_FAILED;
    }
    if (!core_task(self, TASK_RECIPE_PAGE, 3)) {
        snprintf(why, why_size, "its recipe page did not open");
        return stopped(self) ? OPEN_STOPPED : OPEN_FAILED;
    }
    struct optional_string value = core.recognize(self);
    char id[ID_MAX];
    if (!optional_id(&value, id, sizeof id)) {
        snprintf(why, why_size, "the opened recipe was not recognised");
        return stopped(self) ? OPEN_STOPPED : OPEN_FAILED;
    }
    if (strcmp(id, item->id) != 0) {
        snprintf(why, why_size, "the opened recipe was recognised as %s", id);
        return stopped(self) ? OPEN_STOPPED : OPEN_FAILED;
    }
    return OPEN_DONE;
}

enum vacate_outcome {
    VACATE_EMPTY,     /* the slot was empty already: no 清空 */
    VACATE_TAKEN_OUT,
    VACATE_FAILED,
    VACATE_STOPPED,
};

/* One try of 清空 from a recipe page: the back arrow to the facility view, 进驻信息 opens the panel on the right, 清空
   empties the room, then the bottom left button until a recipe page shows: with the panel open its first tap only
   closes the panel. True when it ends on a recipe page, which also means the panel is closed. */
static bool clear_room(void *self)
{
    core_task(self, TASK_BACK, 0);
    if (stopped(self) || !facility_view(self)) {
        return false;
    }
    core_task(self, TASK_STATIONED_INFO, 0);
    /* With the panel closed, 清空's place is the top bar's 龙门币 count: tapped only in the workshop's view (its title
       still matches with the panel open) right after 进驻信息. */
    if (stopped(self) || !facility_view(self)) {
        return false;
    }
    core_task(self, TASK_CLEAR_ROOM, 0);
    for (int tap = 0; tap < RETURN_TAPS && !stopped(self) && facility_view(self); ++tap) {
        core_task(self, TASK_PROCESS_BUTTON, 0);
        if (core_task(self, TASK_RECIPE_PAGE, 2)) {
            return true;
        }
    }
    return false;
}

/* Takes the operator out of the workshop when its crafting is over, whatever their morale: the game's 干员休整, which
   the base shift presses, moves only operators who are not in a work facility, so a tired one would stay there for
   good once every item is at its target. The recipe page's operator slot tells (MaaCore's template for an empty slot,
   no text). Each try starts from a recipe page, which also proves the panel closed: the game remembers it open when
   the room is left, and enter_workshop's one tap on the bottom left button would then only close it. `why` says what
   failed. */
static enum vacate_outcome vacate_workshop(void *self, bool from_scratch, char *why, size_t why_size)
{
    for (int tries = 0;; ++tries) {
        if (stopped(self)) {
            return VACATE_STOPPED;
        }
        if (!enter_workshop(self, from_scratch)) {
            snprintf(why, why_size, "the workshop's recipe page was not reached");
            return stopped(self) ? VACATE_STOPPED : VACATE_FAILED;
        }
        if (core_task(self, TASK_NO_OPERATOR, 1)) {
            if (stopped(self)) {
                return VACATE_STOPPED;
            }
            return tries == 0 ? VACATE_EMPTY : VACATE_TAKEN_OUT;
        }
        if (tries == CLEAR_TRIES) {
            snprintf(why, why_size, "the operator slot was not empty after %d tries of 清空", CLEAR_TRIES);
            return stopped(self) ? VACATE_STOPPED : VACATE_FAILED;
        }
        from_scratch = !clear_room(self);
    }
}

/* The plan's steps ------------------------------------------------------------------------------------------------- */

enum plan_end {
    END_DONE,          /* every want had its turn */
    END_NO_OPERATOR,   /* no workshop operator with full morale is left: planned */
    END_FAILED,        /* pages not recognised twice in a row */
    END_CANCELLED,
};

struct workshop_args {
    void *material_stack;
    int *operation_budget;
    void *processing_task;
    bool *operator_selection_initialized;
};

static long need_of(const struct want *want)
{
    long need = want->target - plan.item[want->item].stock;
    return need > NEED_MAX ? NEED_MAX : need;
}

/* Dry mode: every want opened and recognised, whatever the stock; nothing crafted. */
static enum plan_end dry_workshop(void *self)
{
    int opened = 0;
    int looked = 0;
    bool from_scratch = false;
    for (int index = 0; index < plan.wants; ++index) {
        const struct item *item = &plan.item[plan.want[index].item];
        if (is_chip(item)) {
            continue;
        }
        ++looked;
        char why[160] = "";
        enum open_outcome outcome = open_item(self, item, from_scratch, why, sizeof why);
        if (outcome == OPEN_STOPPED) {
            say("WARN", "dry run: cancelled at %s [%s]", item->name, item->id);
            return END_CANCELLED;
        }
        if (outcome == OPEN_DONE) {
            ++opened;
            say("INFO", "dry run: %s [%s]: found, opened and recognised", item->name, item->id);
        } else {
            say("WARN", "dry run: %s [%s]: %s", item->name, item->id, why);
        }
        from_scratch = outcome != OPEN_DONE;
    }
    say("INFO", "dry run: %d of %d items found, opened and recognised; nothing was crafted", opened, looked);
    return END_DONE;
}

/* `from_scratch` tells at the end whether the next step must start from the base view (the last item failed). */
static enum plan_end run_workshop(void *self, const struct workshop_args *args, int *reached, int *below, bool *from_scratch_out)
{
    int budget_full = *args->operation_budget;
    int failures = 0;
    bool from_scratch = false;
    for (int index = 0; index < plan.wants; ++index) {
        const struct want *want = &plan.want[index];
        struct item *item = &plan.item[want->item];
        long need = need_of(want);
        if (need <= 0 || is_chip(item)) {
            continue;
        }
        ++*below;
        if (stopped(self)) {
            return END_CANCELLED;
        }
        say("INFO", "%s [%s]: %ld of %d, crafting %ld", item->name, item->id, item->stock, want->target, need);
        char why[160] = "";
        enum open_outcome outcome = open_item(self, item, from_scratch, why, sizeof why);
        if (outcome == OPEN_STOPPED) {
            return END_CANCELLED;
        }
        if (outcome == OPEN_FAILED) {
            say("WARN", "%s [%s]: %s; nothing crafted, the next item starts from the base", item->name, item->id, why);
            from_scratch = true;
            if (++failures >= NAVIGATION_FAILURES_MAX) {
                return END_FAILED;
            }
            continue;
        }
        *args->operation_budget = budget_full;
        state.crafting = true;
        state.expected = item->id;
        int result = craft_opened(self, (int)need, args->material_stack, args->operation_budget, args->processing_task, args->operator_selection_initialized);
        state.crafting = false;
        state.expected = NULL;
        int crafted = craft_crafted();
        const char *reason = craft_end_reason(result);
        if (result != RESULT_CANCELLED) {
            craft_say_stop_detail();
        }
        craft_reset();
        switch (result) {
        case RESULT_COMPLETED:
            ++*reached;
            failures = 0;
            from_scratch = false;
            say("INFO", "%s [%s]: reached %d (crafted %d)", item->name, item->id, want->target, crafted);
            break;
        case RESULT_CANCELLED:
            say("WARN", "%s [%s]: cancelled after %d of %ld", item->name, item->id, crafted, need);
            return END_CANCELLED;
        case RESULT_OPERATOR_UNAVAILABLE:
            say("INFO", "%s [%s]: crafted %d of %ld; %s", item->name, item->id, crafted, need, reason);
            return END_NO_OPERATOR;
        case RESULT_INSUFFICIENT_RESOURCES:
            failures = 0;
            from_scratch = false;
            say("WARN", "%s [%s]: crafted %d of %ld; %s; on to the next item", item->name, item->id, crafted, need, reason);
            break;
        default:
            from_scratch = true;
            say("WARN", "%s [%s]: crafted %d of %ld; %s; the next item starts from the base", item->name, item->id, crafted, need, reason);
            if (++failures >= NAVIGATION_FAILURES_MAX) {
                return END_FAILED;
            }
            break;
        }
    }
    *from_scratch_out = from_scratch;
    return END_DONE;
}

/* A dual chip want with pointers to the plan's stocks, which dual_chip.c keeps up to date. */
static struct chip_class chip_class_of(const struct want *want)
{
    struct item *item = &plan.item[want->item];
    struct chip_class chip = {item->id, item->name, want->target, &item->stock, NULL, NULL, NULL, 1, NULL, NULL, NULL, 1};
    for (int part = 0; part < item->ingredients; ++part) {
        struct item *used = &plan.item[item->ingredient[part].item];
        if (strcmp(used->id, CATALYST_ID) == 0) {
            chip.catalyst_id = used->id;
            chip.catalyst_name = used->name;
            chip.catalyst = &used->stock;
            chip.catalyst_each = item->ingredient[part].amount;
        } else {
            chip.pack_id = used->id;
            chip.pack_name = used->name;
            chip.packs = &used->stock;
            chip.packs_each = item->ingredient[part].amount;
        }
    }
    return chip;
}

static int run_plan(void *self, const struct workshop_args *args)
{
    if (!config.valid) {
        say("ERROR", "%s; nothing is crafted", config.problem);
        return RESULT_UNSUPPORTED;
    }
    if (!core.stock) {
        say("ERROR", "the installed MaaCore lacks recognize_material of the material synthesis plugin; nothing is crafted");
        return RESULT_UNSUPPORTED;
    }
    if (!core_task(self, TASK_LOADED, 0)) {
        say("ERROR", "the web UI's tasks are not loaded (maa-cli's user resource); nothing is crafted");
        return RESULT_UNSUPPORTED;
    }
    pause_ms(config.settle_ms); /* MaaCore prints its callbacks (the depot scan) from another thread */
    if (stopped(self)) {
        return RESULT_CANCELLED;
    }
    say("INFO", "asking for plan %d", state.number);
    static char text[PLAN_BYTES_MAX + 1];
    size_t size = 0;
    switch (wait_plan(self, state.number, text, &size)) {
    case WAIT_STOPPED:
        return RESULT_CANCELLED;
    case WAIT_TIMEOUT:
        say("ERROR", "no plan %d from the web UI within %d s; nothing is crafted", state.number, config.plan_ms / 1000);
        return RESULT_UNSUPPORTED;
    case WAIT_UNREADABLE:
        say("ERROR", "plan %d is larger than %d bytes; nothing is crafted", state.number, PLAN_BYTES_MAX);
        return RESULT_UNSUPPORTED;
    case WAIT_READ:
        break;
    }
    int line = 0;
    const char *problem = parse_plan(text, size, &line);
    if (problem != NULL) {
        say("ERROR", "plan %d refused, line %d: %s; nothing is crafted", state.number, line, problem);
        return RESULT_UNSUPPORTED;
    }
    if (plan.none) {
        say("INFO", "the web UI has no plan for this run; nothing is crafted");
        return RESULT_COMPLETED;
    }
    int workshop_wants = 0;
    int pending = 0;
    struct chip_class classes[CHIP_CLASSES_MAX];
    int chips = 0;
    for (int index = 0; index < plan.wants; ++index) {
        struct item *item = &plan.item[plan.want[index].item];
        if (!is_chip(item)) {
            ++workshop_wants;
            pending += need_of(&plan.want[index]) > 0;
        } else if (chips < CHIP_CLASSES_MAX) {
            classes[chips++] = chip_class_of(&plan.want[index]);
        }
    }
    if (config.dry) {
        if (workshop_wants > 0 && dry_workshop(self) == END_CANCELLED) {
            return RESULT_CANCELLED;
        }
        if (chips > 0 && dual_chip_run(self, classes, chips, true) == CHIPS_CANCELLED) {
            return RESULT_CANCELLED;
        }
        return RESULT_COMPLETED;
    }
    if (pending == 0 && chips == 0) {
        say("INFO", "nothing to craft: all %d items are at or above their target", plan.wants);
        return RESULT_COMPLETED;
    }
    if (pending > 0) {
        int reached = 0;
        int below = 0;
        bool from_scratch = false;
        enum plan_end end = run_workshop(self, args, &reached, &below, &from_scratch);
        switch (end) {
        case END_DONE:
            say("INFO", "done: %d of %d items below their target reached it", reached, below);
            break;
        case END_NO_OPERATOR:
            say("INFO", "stopped: %d of %d items below their target reached it; no workshop operator with full morale is left", reached, below);
            break;
        case END_FAILED:
            say("WARN", "stopped: %d of %d items below their target reached it; the workshop's pages were not recognised twice in a row", reached, below);
            from_scratch = true;
            break;
        case END_CANCELLED:
            say("WARN", "cancelled: %d of %d items below their target reached it", reached, below);
            return RESULT_CANCELLED;
        }
        /* Whatever the end (but Stop), the operator leaves the workshop, so the base shift can send them to rest; this
           never changes the run's result. Before the dual chips, which start from the base view. */
        char why[160] = "";
        switch (vacate_workshop(self, from_scratch, why, sizeof why)) {
        case VACATE_EMPTY:
            break;
        case VACATE_TAKEN_OUT:
            say("INFO", "the operator was taken out of the workshop, so the next base shift can send them to a dormitory");
            break;
        case VACATE_FAILED:
            say("WARN", "could not make sure that no operator is left in the workshop (%s); one left there is not sent to a dormitory by the base shift", why);
            break;
        case VACATE_STOPPED:
            return RESULT_CANCELLED;
        }
        if (end == END_FAILED) {
            return RESULT_NAVIGATION_FAILED;
        }
    } else if (workshop_wants > 0) {
        say("INFO", "nothing to craft in the workshop: all %d items are at or above their target", workshop_wants);
    }
    if (chips > 0) {
        switch (dual_chip_run(self, classes, chips, false)) {
        case CHIPS_DONE:
            break;
        case CHIPS_FAILED:
            return RESULT_NAVIGATION_FAILED;
        case CHIPS_CANCELLED:
            return RESULT_CANCELLED;
        }
    }
    return RESULT_COMPLETED;
}

int stock_run(void *self, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized)
{
    state.pending = NULL;
    state.reporting = self;
    const char *previous = say_prefix;
    say_prefix = "stock crafting";
    struct workshop_args args = {material_stack, operation_budget, processing_task, operator_selection_initialized};
    int result = run_plan(self, &args);
    state.crafting = false;
    state.expected = NULL;
    craft_reset();
    say_prefix = previous;
    return result;
}
