/*
 * Shared by the parts of the preloaded hook for MaaCore's material synthesis plugin (DESIGN 7.1 and 7.2), built
 * into one shared object: synthesis_count.c (the originals, the exported replacements and the count logic that
 * crafts a number of units of the opened material), stock_craft.c (库存合成: a plan of items from the web UI,
 * the navigation to each item's recipe and the stock kept while crafting) and dual_chip.c. server_wait.c (DESIGN 7.3)
 * is built into the same object and uses only the log lines from here.
 *
 * Build: cc -shared -fPIC -O2 -Wall -Wextra -o synthesis_count.so synthesis_count.c stock_craft.c dual_chip.c server_wait.c -ldl
 */

#ifndef MAA_WEBUI_SYNTHESIS_HOOK_H
#define MAA_WEBUI_SYNTHESIS_HOOK_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#if !defined(__x86_64__) && !defined(__aarch64__)
#error "written for the x86-64 and AArch64 Linux builds of MaaCore"
#endif

#define EXPORT __attribute__((visibility("default")))
#define HIDDEN __attribute__((visibility("hidden")))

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

/* std::optional<std::string> (libc++): the string in bytes 0 to 23, the engaged flag in byte 24, 32 bytes, returned
   through a hidden pointer (as a C struct of this size is). A libc++ string may be moved by copying its bytes, as long
   as the source is not destroyed afterwards, which C never does. */
struct optional_string {
    unsigned char bytes[32];
};
#define OPTIONAL_STRING_ENGAGED 24

struct libcxx_string {
    unsigned char bytes[24];
};

struct text {
    const char *data;
    size_t size;
};

/* Text helpers (synthesis_count.c) */
HIDDEN struct text string_text(const void *string);
HIDDEN void make_long_string(struct libcxx_string *string, const char *data);
HIDDEN bool text_is(struct text text, const char *name);
/* The item id of an engaged optional<string> into `out` (at most `size` - 1 bytes); false when empty or too long. */
HIDDEN bool optional_id(const struct optional_string *value, char *out, size_t size);

/* Log lines in maa-cli's format, `[YYYY-MM-DD HH:MM:SS LEVEL] <prefix>: message`, one write each. */
HIDDEN void say(const char *level, const char *format, ...) __attribute__((format(printf, 2, 3)));
/* "synthesis count" for 合成数量, "stock crafting" while a 库存合成 run is under way. */
HIDDEN extern const char *say_prefix;
/* The same with a prefix of its own (server_wait.c, which runs beside the crafting parts). */
HIDDEN void say_as(const char *prefix, const char *level, const char *format, ...) __attribute__((format(printf, 3, 4)));

/* MaaCore's own functions, looked up in libMaaCore.so. */
typedef int (*synthesize_fn)(void *self, int depth, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized);
typedef struct optional_int (*read_number_fn)(void *self, const void *task_name);
typedef bool (*run_task_fn)(void *self, const void *task_name, int retry_times);
typedef void (*report_result_fn)(void *self, int result);
typedef bool (*verify_fn)(const void *self, int message, const void *details);
typedef struct optional_string (*recognize_fn)(void *self);
/* InfrastAbstractTask::read_facility_number, a static member: std::string (returned through a hidden pointer, as a C
   struct of this size is) from an operator card of the list (infrast::Oper const&). */
typedef struct libcxx_string (*facility_number_fn)(const void *oper);

struct core_functions {
    bool tried;
    bool ok;    /* the four count-mode functions resolved */
    bool stock; /* verify and recognize_material resolved too */
    synthesize_fn synthesize;
    read_number_fn read_number;
    run_task_fn run_task;
    report_result_fn report_result;
    verify_fn verify;
    recognize_fn recognize;
    facility_number_fn facility_number; /* optional: without it operators without a room stay passed over, as MaaCore does */
};
HIDDEN extern struct core_functions core;
HIDDEN bool resolve(void);
/* MaaCore's run_task with a task name given as C text: one look and a hit, or retry_times + 1 looks. After Stop it
   answers true without acting; an unknown task answers false, also after Stop. */
HIDDEN bool core_task(void *self, const char *name, int retry_times);

/* The count logic (synthesis_count.c): crafts `target` units of the opened material at depth 0, with ingredients
   crafted on the way, in batches read back from the page when the web UI's tasks are loaded. A fresh run state each
   time; the plugin's operator cache and flag are whatever the caller passes. */
HIDDEN int craft_opened(void *self, int target, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized);
/* Units of the opened material crafted by the last craft_opened. */
HIDDEN int craft_crafted(void);
/* Why the last craft_opened ended, as count mode says it after "stopped after x/y: " (NULL for completed). */
HIDDEN const char *craft_end_reason(int result);
/* The detail line of a stop the hook decided (a grey ingredient and its position, ...), if any. */
HIDDEN void craft_say_stop_detail(void);
/* Forget the last craft (between items, so plugin runs that are not ours pass through). */
HIDDEN void craft_reset(void);

/* 库存合成 (stock_craft.c) */
/* verify answered true for `self`: one more Custom run of MiniGame@MaterialSynthesis@Begin. */
HIDDEN void stock_counted(void *self);
/* The plugin's first workshop check of one of our runs, which the plan answers instead. */
HIDDEN bool stock_skips_check(void *self);
/* synthesize_material at depth 0 of one of our runs: the plan replaces the opened material. */
HIDDEN bool stock_claims(void *self);
HIDDEN int stock_run(void *self, void *material_stack, int *operation_budget, void *processing_task, bool *operator_selection_initialized);
/* report_result of one of our runs: MaaCore's own, without count mode's lines. */
HIDDEN bool stock_reports(void *self);
/* A craft of `units` of `item` was seen through (any depth): the plan's stock follows it. */
HIDDEN void stock_crafted(const char *item, int units);
/* The id the opened material must have at depth 0 while an item of the plan is crafted, else NULL. */
HIDDEN const char *stock_expected(void);
/* Stop pressed: a task that never matches answers true (run_task after Stop). */
HIDDEN bool stock_stopped(void *self);
/* The base view, made sure of by its 进驻总览 button: back arrows from a facility, else MaaCore's InfrastBegin chain. */
HIDDEN bool stock_to_base(void *self);
HIDDEN void stock_pause_ms(long milliseconds);
/* How long a factory takes for `units` dual chips: 1 s each on the device, plus a margin. */
HIDDEN long stock_factory_wait_ms(int units);

/* MaaCore's read_number (the plugin's RegionOCRer with a task's roi) with a task name given as C text. */
HIDDEN bool core_number(void *self, const char *name, int *value);

/* 双芯片 of 库存合成 (dual_chip.c): made in a factory after the workshop's items. */
struct chip_class {
    const char *id;        /* the dual chip (3213 ...) */
    const char *name;
    int target;
    long *stock;           /* the plan's stocks, which the step keeps up to date */
    const char *pack_id;   /* its 芯片组 */
    const char *pack_name;
    long *packs;
    int packs_each;        /* the recipe's amounts: 2 and 1 */
    const char *catalyst_id;
    const char *catalyst_name;
    long *catalyst;        /* shared by every class: one class is filled before the next gets any */
    int catalyst_each;
};

enum chip_end {
    CHIPS_DONE,            /* every class had its turn (made, skipped or not needed); the line is set back */
    CHIPS_FAILED,          /* the factory not reached, or its line not set back */
    CHIPS_CANCELLED,
};

/* MaaCore's role name of a dual chip id (ChooseDualchip-<role>), else NULL. */
HIDDEN const char *dual_chip_role(const char *id);
HIDDEN enum chip_end dual_chip_run(void *self, struct chip_class *classes, int count, bool dry);

#endif
