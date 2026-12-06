# Third-party components

Impor itself is MIT (see [LICENSE](LICENSE)). The repository and the release
archives bundle the following third-party components, each under its own
license. This file exists because a MIT `LICENSE` file at the repository root
does **not** cover them, and shipping them without a notice is a licensing
problem rather than a documentation gap.

## TinyCC (tcc)

- Files: `impor/tcc/tcc.exe`, `impor/tcc/x86_64-win32-tcc.exe`,
  `impor/tcc/libtcc.dll`, `impor/tcc/libtcc1-32.a`, `impor/tcc/libtcc1-64.a`,
  `impor/tcc/libtcc.h`, `impor/tcc/libtcc.def`, `impor/tcc/tcc-doc.html`,
  `impor/tcc/tcc-win32.txt`
- License: **LGPL-2.1** (Tiny C Compiler, Fabrice Bellard and contributors)
- What it is used for: the C backend compiles generated C to a COFF object /
  executable. `libtcc.dll` is used for in-process compilation.
- Obligations that apply to us: keep the license text and copyright notice
  available, state that tcc is used and unmodified (or publish our
  modifications if we ever patch it), and make the corresponding source
  available — a written offer plus a URL satisfies this in practice.
- Where to get the source: <https://repo.or.cz/tinycc.git> (upstream).

**If the release archive contains tcc binaries, it must ship this notice.** The
current archives under `dist/` and the `*-Windows-x64.zip` releases do not carry
one, which is the concrete defect this file fixes.

## Bundled C headers (MinGW-w64 / tcc runtime headers)

- Files: `impor/tcc/include/**` (`windows.h`, `winnt.h`, `stdio.h`, and the rest)
- License: MinGW-w64 headers are distributed under a permissive
  public-domain-style license; a few carry BSD-style notices in the file header.
- What it is used for: making `#include <windows.h>` compile under tcc.

## Python (packaged editor)

- Files: `dist/ImporPortable.exe`, `dist/srv_pack.exe`, `ImporPortable.exe`,
  `Impor编辑器.exe` (PyInstaller one-file bundles)
- License: PSF License (Python 3.x), plus PyInstaller's GPL-with-exception for
  the bootloader.
- Note: PyInstaller's exception means the bundled executable does not have to be
  GPL, but the bootloader's license must still be acknowledged.

## SQLite / zlib / libpng (native bindings)

- Files: `bindings/**`, `impor/native/**` as applicable
- License: SQLite is public domain; zlib is zlib-licensed; libpng is
  libpng-licensed.
- Note: only relevant for builds that link them statically. Verify per release.

---

## Checklist for a release

1. `LICENSE` (MIT) is present at the archive root.
2. This file is present at the archive root.
3. If `impor/tcc/` is included, the LGPL-2.1 text is included too (as
   `impor/tcc/COPYING`) and the source URL above is stated.
4. If PyInstaller bundles are included, the PSF license text is included.
5. `python tools/verify_release.py` passes.