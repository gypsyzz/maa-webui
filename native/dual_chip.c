/*
 * 双芯片 of 库存合成 (DESIGN 7.2): dual chips made in a factory, after the workshop's items, by stock_craft.c's plan.
 * Built with synthesis_count.c and stock_craft.c into one shared object; the workshop's part does not depend on it.
 * Modelled on MaaCore's own OperProgressProcessTask::manufacture_dual_chip, record_factory_state and
 * restore_factory_state, whose tasks it uses where they fit.
 *
 * For each class in the plan's order (先锋, 近卫, 重装, 狙击, 术师, 医疗, 辅助, 特种): n = the smallest of target - stock,
 * 芯片组 / 2, 芯片助剂 left and 10 (each takes 5 of the factory's 54 places); 芯片助剂 is shared, so one class is filled
 * before the next gets any. Nothing is bought or converted; a class that cannot be made says why in a normal line.
 * Nothing to make at all: no navigation.
 *
 * In a factory: the base view (as for the workshop), a 制造站 tile looked for first and the view swiped to the left
 * only when none is there (up to 3 times), the tile found by its colour stripe
 * (MaaCore's InfrastMfg / InfrastMfgMini) and tapped; a tile with finished goods only collects them at the first tap,
 * so while the base view still shows it is tapped again, at most 3 times. The bottom left button, then the production
 * page must show (its facility list tab, as MaaCore's OperProgress@MfgPage); another facility is left with the back
 * arrow. The line's product is recorded by its flag (赤金, 作战记录, 源石碎片, 芯片); not recognised: nothing is changed.
 * Per class: the product list, the chip tab, the class's dual chip (MaaCore's tasks); the page must show its change
 * dialog (a short ingredient keeps the list open: skipped); + n - 1 times, the number read back (anything but n: the
 * cross, skipped); the check and MaaCore's final confirmation; the page must show a chip product; a wait of 1 s a unit
 * and a margin; 收取. The stock follows: + n dual chips, - 2n 芯片组, - n 芯片助剂, with a crafted line carrying the ids.
 * Afterwards the line is set back to what it made, always (MaaCore's chains, which set the number to the most), up to
 * 3 tries, each checked by the product's flag; a line that made chips is left as it is, as MaaCore does. A line not set
 * back is an ERROR naming the product, and the step fails; Stop while the line is changed is a WARN saying the same.
 * Dry mode: up to the chip list, each wanted class looked for without a tap, back with the back arrow; nothing changed.
 */

#include <stdio.h>
#include <string.h>

#include "synthesis_hook.h"

#define PER_RUN_MAX 10
#define ENTER_ATTEMPTS 3
#define TILE_TAPS_MAX 3
#define RESTORE_TRIES 3

#define TASK_BASE_VIEW "MaaWebuiStockBaseView"
#define TASK_BACK "MaaWebuiStockBack"
#define TASK_BUTTON "MaaWebuiStockProcessButton"
#define TASK_SWIPE_LEFT "MaaWebuiStockBaseSwipeLeft"
#define TASK_TILE "MaaWebuiStockMfgTile"
#define TASK_TILE_MINI "MaaWebuiStockMfgTileMini"
#define TASK_PAGE "MaaWebuiStockMfgPage"
#define TASK_PRODUCT_PREFIX "MaaWebuiStockMfgProduct"
#define TASK_POPUP "MaaWebuiStockChangePopup"
#define TASK_COUNT "MaaWebuiStockChipCount"
#define TASK_CANCEL "MaaWebuiStockChipCancel"
#define TASK_COLLECT "MaaWebuiStockMfgCollect"
#define TASK_SEEN_PREFIX "MaaWebuiStockDualchipSeen-"

/* MaaCore's own tasks (resource/tasks.json). */
#define TASK_PRODUCT_LIST "ChooseProductList"
#define TASK_CHIP_TAB "ChooseChipTab"
#define TASK_CHIP_TAB_SHOWN "ChooseChipTabSelected"
#define TASK_CHOOSE_PREFIX "ChooseDualchip-"
#define TASK_INCREASE "ClickProductIncrease"
#define TASK_CONFIRM "ConfirmProductChange"
#define TASK_VERIFY_PREFIX "VerifyProductChangedTo"

static const struct {
    const char *id;
    const char *role;
} roles[] = {
    {"3213", "Pioneer"},
    {"3223", "Warrior"},
    {"3233", "Tank"},
    {"3243", "Sniper"},
    {"3253", "Caster"},
    {"3263", "Medic"},
    {"3273", "Support"},
    {"3283", "Special"},
};

/* What a factory line makes, as MaaCore records it, and MaaCore's chain that sets it back (NULL: left as it is). */
struct product {
    const char *key;
    const char *name;
    const char *restore;
};

static const struct product products[] = {
    {"PureGold", "赤金", "ChoosePureGoldTab"},
    {"BattleRecord", "作战记录", "ChooseBattleRecord"},
    {"OriginiumShard", "源石碎片", "ChooseOriginiumShardTab"},
    {"Chip", "芯片", NULL},
};

const char *dual_chip_role(const char *id)
{
    for (size_t index = 0; index < sizeof roles / sizeof roles[0]; ++index) {
        if (strcmp(roles[index].id, id) == 0) {
            return roles[index].role;
        }
    }
    return NULL;
}

static bool task_with(void *self, const char *prefix, const char *suffix, int retry_times)
{
    char name[64];
    snprintf(name, sizeof name, "%s%s", prefix, suffix);
    return core_task(self, name, retry_times);
}

/* The number of a class to make now, and why it is fewer than its need (empty when it is not). */
static int units_of(const struct chip_class *chip, long need, char *why, size_t why_size)
{
    long by_packs = *chip->packs / chip->packs_each;
    long by_catalyst = *chip->catalyst / chip->catalyst_each;
    long units = need;
    why[0] = '\0';
    if (by_packs < units) {
        units = by_packs;
        if (by_packs == 0) {
            snprintf(why, why_size, "fewer than %d %s [%s] (%ld)", chip->packs_each, chip->pack_name, chip->pack_id, *chip->packs);
        } else {
            snprintf(why, why_size, "%ld %s [%s] are enough for %ld", *chip->packs, chip->pack_name, chip->pack_id, by_packs);
        }
    }
    if (by_catalyst < units) {
        units = by_catalyst;
        if (by_catalyst == 0) {
            snprintf(why, why_size, "no %s [%s] left for it", chip->catalyst_name, chip->catalyst_id);
        } else {
            snprintf(why, why_size, "%ld %s [%s] left for it", *chip->catalyst, chip->catalyst_name, chip->catalyst_id);
        }
    }
    if (PER_RUN_MAX < units) {
        units = PER_RUN_MAX;
        snprintf(why, why_size, "at most %d a class and run (the factory's places)", PER_RUN_MAX);
    }
    return (int)units;
}

/* The production page of a factory, from anywhere in the base: see the file comment. */
static bool enter_factory(void *self)
{
    for (int attempt = 0; attempt < ENTER_ATTEMPTS; ++attempt) {
        if (!stock_to_base(self)) {
            return false;
        }
        /* The base view keeps its scroll: look first, swipe to the left only when no factory is there. */
        bool tapped = false;
        for (int swipe = 0; swipe < 4 && !tapped; ++swipe) {
            if (swipe > 0) {
                core_task(self, TASK_SWIPE_LEFT, 0);
            }
            tapped = core_task(self, TASK_TILE, 1) || core_task(self, TASK_TILE_MINI, 0);
        }
        if (!tapped) {
            continue;
        }
        /* A tile with finished goods only collects them: the base view is still there, so tap it again. */
        for (int tap = 1; tap < TILE_TAPS_MAX && core_task(self, TASK_BASE_VIEW, 1); ++tap) {
            if (stock_stopped(self) || !(core_task(self, TASK_TILE, 1) || core_task(self, TASK_TILE_MINI, 0))) {
                break;
            }
        }
        if (stock_stopped(self)) {
            return false;
        }
        if (core_task(self, TASK_BASE_VIEW, 0)) {
            continue;
        }
        core_task(self, TASK_BUTTON, 0);
        if (core_task(self, TASK_PAGE, 2)) {
            return true;
        }
        /* not a factory: the next attempt leaves it with the back arrow (stock_to_base) */
    }
    return false;
}

/* More looks for the 产品 label that opens the product list, about 0.65 s each: after 收取 it is out of sight for some
   seconds (between 3 and 6 on a device). */
#define PRODUCT_LIST_RETRIES 10

/* The production page again, with the back arrow (from the product list) when it is not shown. */
static bool back_to_page(void *self)
{
    for (int step = 0; step < 3; ++step) {
        if (core_task(self, TASK_PAGE, 0) && !core_task(self, TASK_CHIP_TAB_SHOWN, 0)) {
            return true;
        }
        if (stock_stopped(self)) {
            return false;
        }
        core_task(self, TASK_BACK, 0);
    }
    return core_task(self, TASK_PAGE, 1);
}

static const struct product *record_product(void *self)
{
    for (int look = 0; look < 2; ++look) {
        for (size_t index = 0; index < sizeof products / sizeof products[0]; ++index) {
            if (task_with(self, TASK_PRODUCT_PREFIX, products[index].key, 0)) {
                return &products[index];
            }
        }
    }
    return NULL;
}

/* Sets the line back to `before` with MaaCore's chain, which selects the product, sets the number to the most and
   confirms; each try checked by the product's flag. */
static bool restore(void *self, const struct product *before)
{
    if (before->restore == NULL) {
        return true;
    }
    for (int attempt = 0; attempt < RESTORE_TRIES; ++attempt) {
        if (stock_stopped(self)) {
            return false;
        }
        back_to_page(self);
        if (task_with(self, TASK_VERIFY_PREFIX, before->key, 0)) {
            return true;
        }
        core_task(self, TASK_PRODUCT_LIST, PRODUCT_LIST_RETRIES);
        core_task(self, before->restore, 1);
        if (task_with(self, TASK_VERIFY_PREFIX, before->key, 1)) {
            return true;
        }
    }
    return false;
}

/* The chip list: the product list, the chip tab, made sure of. */
static bool open_chip_list(void *self)
{
    core_task(self, TASK_PRODUCT_LIST, PRODUCT_LIST_RETRIES);
    core_task(self, TASK_CHIP_TAB, 1);
    return core_task(self, TASK_CHIP_TAB_SHOWN, 1);
}

enum class_outcome {
    CLASS_MADE,
    CLASS_SKIPPED,
    CLASS_LOST,        /* the production page is gone: the step ends (and the line is set back) */
    CLASS_STOPPED,
};

static enum class_outcome make_class(void *self, struct chip_class *chip, int units, bool *changed)
{
    const char *role = dual_chip_role(chip->id);
    if (!open_chip_list(self)) {
        if (stock_stopped(self)) {
            return CLASS_STOPPED;
        }
        say("WARN", "%s [%s]: the factory's chip list did not open; no dual chip is made", chip->name, chip->id);
        back_to_page(self);
        return CLASS_LOST;
    }
    bool chosen_task = task_with(self, TASK_CHOOSE_PREFIX, role, 1);
    if (stock_stopped(self)) {
        return CLASS_STOPPED;
    }
    if (!chosen_task) {
        say("WARN", "%s [%s]: not found in the factory's chip list; skipped", chip->name, chip->id);
        return back_to_page(self) ? CLASS_SKIPPED : CLASS_LOST;
    }
    if (!core_task(self, TASK_POPUP, 1)) {
        say("WARN", "%s [%s]: the game did not take it (an ingredient is short); skipped", chip->name, chip->id);
        return back_to_page(self) ? CLASS_SKIPPED : CLASS_LOST;
    }
    for (int press = 1; press < units; ++press) {
        if (stock_stopped(self)) {
            return CLASS_STOPPED;
        }
        core_task(self, TASK_INCREASE, 0);
    }
    int chosen = 0;
    bool read = core_number(self, TASK_COUNT, &chosen);
    if (stock_stopped(self)) {
        return CLASS_STOPPED;
    }
    if (!read || chosen != units) {
        if (read) {
            say("WARN", "%s [%s]: the number chosen was read as %d, not %d; cancelled, skipped", chip->name, chip->id, chosen, units);
        } else {
            say("WARN", "%s [%s]: the number chosen could not be read; cancelled, skipped", chip->name, chip->id);
        }
        core_task(self, TASK_CANCEL, 0);
        return back_to_page(self) ? CLASS_SKIPPED : CLASS_LOST;
    }
    core_task(self, TASK_CONFIRM, 1);
    *changed = true;
    if (stock_stopped(self)) {
        return CLASS_STOPPED;
    }
    if (core_task(self, TASK_POPUP, 0)) {
        say("WARN", "%s [%s]: the change was not taken; cancelled, skipped", chip->name, chip->id);
        core_task(self, TASK_CANCEL, 0);
        return back_to_page(self) ? CLASS_SKIPPED : CLASS_LOST;
    }
    if (!task_with(self, TASK_PRODUCT_PREFIX, "Chip", 1)) {
        say("WARN", "%s [%s]: the page does not show a chip product after the change; not counted", chip->name, chip->id);
        return back_to_page(self) ? CLASS_SKIPPED : CLASS_LOST;
    }
    /* 1 s a unit on the device, plus a margin; Stop is asked about every second. */
    long wait = stock_factory_wait_ms(units);
    for (long waited = 0; waited < wait; waited += 1000) {
        if (stock_stopped(self)) {
            return CLASS_STOPPED;
        }
        stock_pause_ms(wait - waited < 1000 ? wait - waited : 1000);
    }
    core_task(self, TASK_COLLECT, 0);
    *chip->stock += units;
    *chip->packs -= (long)units * chip->packs_each;
    *chip->catalyst -= (long)units * chip->catalyst_each;
    if (*chip->packs < 0) {
        *chip->packs = 0;
    }
    if (*chip->catalyst < 0) {
        *chip->catalyst = 0;
    }
    say("INFO", "crafted %d [%s] in the factory, from %d [%s] and %d [%s]", units, chip->id, units * chip->packs_each, chip->pack_id, units * chip->catalyst_each, chip->catalyst_id);
    return CLASS_MADE;
}

static enum chip_end dry_run(void *self, struct chip_class *classes, int count)
{
    if (!enter_factory(self)) {
        if (stock_stopped(self)) {
            return CHIPS_CANCELLED;
        }
        say("WARN", "dry run: the production page of a factory was not reached");
        return CHIPS_DONE;
    }
    const struct product *before = record_product(self);
    if (before != NULL) {
        say("INFO", "dry run: the factory's line makes %s", before->name);
    } else {
        say("WARN", "dry run: the factory's product was not recognised; a run would change nothing");
    }
    if (!open_chip_list(self)) {
        say("WARN", "dry run: the factory's chip list did not open");
        back_to_page(self);
        return stock_stopped(self) ? CHIPS_CANCELLED : CHIPS_DONE;
    }
    int found = 0;
    for (int index = 0; index < count; ++index) {
        if (stock_stopped(self)) {
            return CHIPS_CANCELLED;
        }
        if (task_with(self, TASK_SEEN_PREFIX, dual_chip_role(classes[index].id), 1)) {
            ++found;
            say("INFO", "dry run: %s [%s]: found in the factory's chip list", classes[index].name, classes[index].id);
        } else {
            say("WARN", "dry run: %s [%s]: not found in the factory's chip list", classes[index].name, classes[index].id);
        }
    }
    bool back = back_to_page(self);
    if (stock_stopped(self)) {
        return CHIPS_CANCELLED;
    }
    say(back ? "INFO" : "WARN", "dry run: %d of %d dual chips found in the factory's chip list; %s; nothing was made", found, count, back ? "back on the production page" : "the production page did not show again");
    return CHIPS_DONE;
}

enum chip_end dual_chip_run(void *self, struct chip_class *classes, int count, bool dry)
{
    if (dry) {
        return dry_run(self, classes, count);
    }
    int planned[16] = {0};
    int classes_to_make = 0;
    for (int index = 0; index < count && index < 16; ++index) {
        struct chip_class *chip = &classes[index];
        long need = chip->target - *chip->stock;
        if (need <= 0) {
            continue;
        }
        /* 芯片助剂 is shared: what the classes before this one will use is not there for it. */
        long reserved = 0;
        for (int before = 0; before < index; ++before) {
            reserved += (long)planned[before] * classes[before].catalyst_each;
        }
        *chip->catalyst -= reserved;
        char why[160];
        int units = units_of(chip, need, why, sizeof why);
        *chip->catalyst += reserved;
        planned[index] = units;
        if (units <= 0) {
            say("INFO", "%s [%s]: %ld of %d; not made: %s", chip->name, chip->id, *chip->stock, chip->target, why);
        } else if (why[0] != '\0') {
            say("INFO", "%s [%s]: %ld of %d, making %d (%s)", chip->name, chip->id, *chip->stock, chip->target, units, why);
            ++classes_to_make;
        } else {
            say("INFO", "%s [%s]: %ld of %d, making %d", chip->name, chip->id, *chip->stock, chip->target, units);
            ++classes_to_make;
        }
    }
    if (classes_to_make == 0) {
        say("INFO", "dual chips: nothing to make");
        return CHIPS_DONE;
    }
    if (stock_stopped(self)) {
        return CHIPS_CANCELLED;
    }
    if (!enter_factory(self)) {
        if (stock_stopped(self)) {
            return CHIPS_CANCELLED;
        }
        say("WARN", "dual chips: the production page of a factory was not reached; nothing was made");
        return CHIPS_FAILED;
    }
    const struct product *before = record_product(self);
    if (before == NULL) {
        say("WARN", "dual chips: the factory's product was not recognised, so it could not be set back; nothing was changed");
        return CHIPS_DONE;
    }
    bool changed = false;
    bool lost = false;
    bool cancelled = false;
    int made = 0;
    int units_made = 0;
    for (int index = 0; index < count && index < 16 && !lost && !cancelled; ++index) {
        if (planned[index] <= 0) {
            continue;
        }
        if (stock_stopped(self)) {
            cancelled = true;
            break;
        }
        switch (make_class(self, &classes[index], planned[index], &changed)) {
        case CLASS_MADE:
            ++made;
            units_made += planned[index];
            break;
        case CLASS_SKIPPED:
            break;
        case CLASS_LOST:
            lost = true;
            break;
        case CLASS_STOPPED:
            cancelled = true;
            break;
        }
    }
    if (cancelled || stock_stopped(self)) {
        if (changed && before->restore != NULL) {
            say("WARN", "stopped while a factory line was changed to dual chips; it made %s before and has to be set back by hand", before->name);
        }
        return CHIPS_CANCELLED;
    }
    bool restored = restore(self, before);
    if (stock_stopped(self)) {
        if (changed && before->restore != NULL) {
            say("WARN", "stopped while a factory line was changed to dual chips; it made %s before and has to be set back by hand", before->name);
        }
        return CHIPS_CANCELLED;
    }
    if (!restored) {
        say("ERROR", "the factory line could not be set back to %s, which it made before; it has to be set back by hand", before->name);
        return CHIPS_FAILED;
    }
    const char *line = before->restore == NULL ? "the line made chips before and is left on dual chips, as MaaCore does" : changed ? "the line makes its product again" : "the line was not changed";
    say(lost ? "WARN" : "INFO", "dual chips: %d made in %d of %d classes; %s%s", units_made, made, classes_to_make, line, lost ? "; the factory's pages were lost on the way" : "");
    return lost ? CHIPS_FAILED : CHIPS_DONE;
}
