/*
 * Loads tests/fake_maacore.c's libMaaCore.so the way maa-cli loads MaaCore (dlopen by path, RTLD_LAZY |
 * RTLD_LOCAL) and runs its fake_run(). Usage: fake_maacore_driver <path to libMaaCore.so> [key=value ...]
 */

#include <dlfcn.h>
#include <stdio.h>

int main(int argc, char **argv)
{
    if (argc < 2) {
        fprintf(stderr, "usage: %s <libMaaCore.so> [key=value ...]\n", argv[0]);
        return 2;
    }
    void *library = dlopen(argv[1], RTLD_LAZY | RTLD_LOCAL);
    if (library == NULL) {
        fprintf(stderr, "driver: %s\n", dlerror());
        return 2;
    }
    void *entry = dlsym(library, "fake_run");
    if (entry == NULL) {
        fprintf(stderr, "driver: %s\n", dlerror());
        return 2;
    }
    int (*run)(int, char **);
    *(void **)&run = entry;
    return run(argc - 2, argv + 2);
}
