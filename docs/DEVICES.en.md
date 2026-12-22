[简体中文](DEVICES.md) | English

# Connecting the Android device

maa-webui drives an Android device that is already set up, with Arknights installed and logged in. This page is about connecting it: the address, the resolution, the touch mode, a container that the web UI starts and stops, and the known traps. `scripts/install.sh` asks for the device and checks it; later you change it under Settings → Connection (and Settings → Container).

## Which one

| | Redroid in Docker | Waydroid | AVD or another emulator | Phone |
|---|---|---|---|---|
| Several people on one machine | yes, a container each | no, one Waydroid per machine | possible, heavy | a phone each |
| The web UI starts it before a run and stops it after | yes | starts it; stops it only with Exit Container (below) | no | no |
| Address | `127.0.0.1:<port>` | `<IP>:5555` | `emulator-5554` | serial, or `<IP>:<port>` |

After tasks complete (任务完成后) on the Farming page: Exit Arknights closes only the game; Exit Container stops the Docker container or Waydroid as soon as the task list has ended.

Creating one: Redroid, see [redroid-doc](https://github.com/remote-android/redroid-doc), or the ready recipe for a Redroid 13 container with libhoudini, from nothing: [redroid-houdini-maa](https://github.com/gypsyzz/redroid-houdini-maa). Waydroid: [waydro.id](https://waydro.id/). AVD: [Android Studio's device manager](https://developer.android.com/studio/run/managing-avds).

## What every device needs

- **Resolution 16:9, at least 1280x720.** 1280x720 is best. The installation's check and the readiness check say when it is not.
- **ARM64 apps.** Arknights is ARM only. On an x86 machine Android needs a translation layer, libhoudini or libndk. **Use libhoudini**: with libndk the game freezes on entering a stage, or the stage counts as won outright. The check looks for `arm64-v8a` in `ro.product.cpu.abilist`.
- **Touch mode.** Keep the default, MaaTouch: it does not need `/dev/input`. Minitouch does not work in Waydroid (no `/dev/input/eventN`) nor on Android 10 and later while SELinux is `Enforcing`.
- **adb has no password.** Whoever reaches the adb port controls the device. Keep it on `127.0.0.1`, or at least off the internet.
- **The game, installed and logged in** once by hand. MAA cannot log in for you.

## Redroid in Docker

Needs Docker and the kernel's binder module (see redroid-doc for your distribution); on x86, libhoudini in the image (the recipe above has it).

- Publish adb on loopback only: `-p 127.0.0.1:5555:5555`. A second container takes another host port (`127.0.0.1:5556:5555`, …) and a data folder of its own.
- Address: `127.0.0.1:5555` (the host port). The installation lists containers whose image names redroid or that publish 5555, with that address.
- Resolution: set when the container is created (see redroid-doc; the recipe sets 1280x720).
- Start and stop: the web UI can start the container before a run and stop it some minutes after, as MAA on Windows does with the emulator (choose the container under Settings → Container; until then `MAA_WEBUI_CONTAINER` in `local.env`). Switch the stop off if you also play on it yourself. Give every instance its own container: two instances with one container start and stop it for each other.
- Your user needs permission for docker (the `docker` group), for the installation and for the service.

## Waydroid

Needs a Wayland session and the binder module (see waydro.id); on x86, libhoudini ([waydroid_script](https://github.com/casualsnek/waydroid_script) or [Waydroid Helper](https://github.com/waydroid-helper/waydroid-helper) install it).

- One Waydroid per machine: for several people use Redroid.
- Address: the `IP address` that `waydroid status` shows plus `:5555`; or leave it empty under Settings → Connection and the web UI finds it. Start Waydroid before the installation, so that its device can be checked.
- Start: a run starts Waydroid when it is off, and leaves it running. Waydroid needs a desktop (Wayland) session, so a timed run can start it only while somebody is logged in to the desktop.
- Resolution, then restart Waydroid:

  ```sh
  waydroid prop set persist.waydroid.width 1280
  waydroid prop set persist.waydroid.height 720
  ```

- Touch mode: not Minitouch (see above).

## AVD and other emulators

- AVD: 16:9 above 720p; an x86_64 system image (for example R, API 30, Android 11). Address: what `adb devices` lists, for example `emulator-5554`. Not Minitouch on Android 10 and later with SELinux `Enforcing`.
- Genymotion: Android with an x86_64 base, light, but Arknights tends to crash in it. Not tested much.
- Other emulators that offer adb: their adb address, as the emulator documents it.

## Phone

- Switch on USB debugging (Developer options), connect it, and accept the prompt on the phone (tick Always allow). Until then adb reports it as `unauthorized`.
- Address: the serial that `adb devices` lists; over the network, `<IP>:<port>`.
- MAA needs 16:9: most phones today are longer and do not work as they are.

## Known traps

- `unauthorized`: the prompt on the device was not accepted.
- The game freezes on entering a stage, or stages count as won at once: that is libndk; use libhoudini.
- An adb port open to the network: anyone there controls the device.
- The device runs but the readiness check cannot reach it: compare the address under Settings → Connection with the one above, then `scripts/install.sh --check`.

MAA's own guide for Linux devices: [maa.plus](https://maa.plus/).
