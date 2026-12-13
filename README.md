# driversf-forza

Adds the cars from your own Forza Horizon and Forza Motorsport 4 discs (Xbox 360)
to Driver: San Francisco on PC. The cars are built on your PC from your discs; this
project ships no game or Forza files.

## What you need

- Windows 10 or 11.
- Driver: San Francisco for PC, version 1.04, with its original game files.
- Your Forza disc images (`.iso`, any file names): Forza Horizon, and Forza
  Motorsport 4 discs 1 and 2, plus any downloaded FM4 car packs (Xbox 360 LIVE
  packages; [details](INSTALL.md#forza-motorsport-4-dlc-packages)). A car that
  is only on a disc you don't have is skipped. Forza Horizon 2 isn't used yet
  ([#162](https://github.com/xob0t/driversf-forza/issues/162)).
- The Microsoft Visual C++ 2015-2022 Redistributable, **x86**
  (<https://aka.ms/vs/17/release/vc_redist.x86.exe>). The installer checks for it.
- About 22 GB of free disk space (the installer checks it before it starts). The
  first build takes one to a few hours, depending on the PC; it runs at low
  priority, so the PC stays usable.

## Install

1. Download the latest `driversf-forza-<version>.zip` from
   [Releases](https://github.com/xob0t/driversf-forza/releases) and unzip it.
2. Put your Forza `.iso` files in its `assets` folder.
3. Close the game and double-click `install.cmd`. Windows may say it can't
   verify the publisher (the zip came from the internet): click **Run**. To
   skip that warning, right-click the zip before unzipping it, choose
   **Properties** and tick **Unblock**.

The first time, it asks for your game folder (the one with `Driver.exe`) and
remembers it. It installs [uv](https://docs.astral.sh/uv/) if you don't have it,
builds every car, backs up your save, and installs each car as a file of its own
beside the game's files: no game file is replaced. Run it again after an update:
only what changed is rebuilt. Over an install of version 0.1.8 or earlier, which
replaced game files, it puts those files back and moves the cars to the new
layout; every car keeps its ID, and with it its unlocked and owned flags in your
save.

## Uninstall

In a terminal in the unzipped folder, `.\install.cmd --uninstall` removes the cars and
everything the installer added.

What the installer changes, your save game, and the known limits:
[INSTALL.md](INSTALL.md).

## Reporting a bug

Reporting a bug: run `.\install.cmd --report` and attach the zip, with a
screenshot and the car's name ([what is in it](INSTALL.md#reporting-a-bug)).

## Acknowledgements

- [DriverNGToolkit](https://github.com/xob0t/DriverNGToolkit)
  (SoapyMan, ReHamster; fork carrying fixes until upstream resolves
  [ReHamster/DriverNGToolkit#2](https://github.com/ReHamster/DriverNGToolkit/issues/2),
  [#3](https://github.com/ReHamster/DriverNGToolkit/issues/3),
  [#4](https://github.com/ReHamster/DriverNGToolkit/issues/4) and
  [#5](https://github.com/ReHamster/DriverNGToolkit/issues/5)):
  DriverNGHook, which runs the registration Lua.
- [Driver-SF-Traffic-Extension](https://github.com/F3nd3rB3nd3r/Driver-SF-Traffic-Extension)
  (F3nd3rB3nd3r): research into vehicle-provider maps, the model-audio registry
  and traffic streaming limits, used to correct the optional vehicle-slot raise.
- [driver-tools](https://github.com/Fireboyd78/driver-tools) (Fireboyd78):
  Driver chunk, model and hierarchy formats.
- [carbin-garage](https://github.com/ItsNotPaths/carbin-garage) (ItsNotPaths):
  the Forza carbin format description.
- [ForzaTech-extraction-tools](https://github.com/Doliman100/ForzaTech-extraction-tools)
  (Doliman100): Forza string table and data layouts.
- [Ultimate ASI Loader](https://github.com/ThirteenAG/Ultimate-ASI-Loader) (ThirteenAG).
- [vgmstream](https://github.com/vgmstream/vgmstream): decoding Forza's XMA engine audio.
- [unluac](https://sourceforge.net/projects/unluac/): decompiling the game's Lua.
- [Ghidra](https://github.com/NationalSecurityAgency/ghidra) and
  [Capstone](https://github.com/capstone-engine/capstone): reverse engineering `Driver.exe`.
- Reflections and Ubisoft for Driver: San Francisco; Turn 10 and Playground
  Games for Forza Motorsport 4 and Forza Horizon.

## License

[MIT](LICENSE). The game files and Forza assets are not covered and are not
included.

Developers: see [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md).
