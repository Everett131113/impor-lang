# Impor (I++)

A programming language built from scratch — lexer, parser, AST, tree-walking
interpreter, C backend, WebAssembly backend, its own bytecode VM, a
register-based optimizing compiler, and an x86-64 native AOT backend that emits
ELF64 and PE32+ without any external toolchain.

It also has a small kernel: Impor-compiled code runs at ring 0, owns its page
tables, gets preempted by a 100 Hz timer, and can drop to CPL3 and come back
through an `int 0x80` gate.

Current version: **5.26.0**. License: MIT.

> Read the "What this is not" section before forming an opinion. It is written
> to save you time, not to sell you anything.

---

## 30-second quickstart (Windows)

1. Unzip `Impor-<version>-Windows-x64.zip`.
2. Double-click `开始这里.bat` — it runs `examples\quickstart\hello.impor`.
3. Or from a terminal:

```
impor.bat run examples\quickstart\hello.impor
impor.bat build examples\quickstart\hello.impor -o hello.exe
```

`impor.bat` first tries the native launcher (`impor-fast.exe`); on a cache miss
it falls back to the Python driver. See [Host dependency](#host-dependency).

Linux / macOS: `python Impor.py run script.impor` (Python 3.8+ required).

---

## What this is

- **A complete, honest compiler pipeline.** Source goes through a hand-written
  lexer, a hand-written parser, an AST, then one of several backends. Nothing
  is delegated to a parser generator or an external assembler.
- **A real native backend.** `Native64` emits machine code bytes directly:
  ELF64 on Linux, PE32+ on Windows, zero external toolchain, single-file binary
  output. It covers floating point via SSE2, heap containers, closures, stack
  arguments, `for-in`, generic monomorphization and debug line info.
- **A second, independent implementation.** The self-hosted C backend
  (`impor\imporc.exe`) is written in Impor, compiles Impor, and reaches a
  fixpoint: A → B → C → D are byte-identical.
- **A bytecode VM (NVM) and an optimizing compiler (OPTC).** Both are original
  code, not wrappers around something else.
- **A full toolchain around the language**: REPL, debugger (DAP), LSP, formatter,
  linter, package manager, VS Code extension, and a graphical editor.
- **A kernel**: ring 0 entry, identity-mapped page tables, own frame allocator,
  preemptive scheduler, IDT + 8259 + PIT, FPU/XMM state save, CPL3 drop, and an
  ELF loader that parses a Multiboot module and runs it in user mode.

## What this is not

This part is the point of the README, so it is not softened.

| Claim people make | Reality |
| --- | --- |
| "It's a toy / a transpiler to Python" | There is a transpiler, but it is one of five backends. The native AOT path emits machine code with no Python and no C involved. |
| "It's a systems language" | Not yet. A ring0 kernel exists and runs Impor-compiled code, but there are no drivers, no VFS, no process abstraction, and the kernel-side syscall path only speaks `int 0x80`. Single-arch (x86-64). |
| "It's self-hosted" | Partly. The `imcc` + tcc chain is self-hosted and reaches fixpoint. `impor run` and the packaged editor still start a Python process. |
| "The compiler is production quality" | No. The self-hosted compiler allocates and does not free; it is fine for a single compile of a normal source file and not fine for a long-lived process. |
| "Rust-level safety" | No. There is overflow checking and a range proof pass, but no borrow checker, no lifetime analysis, no aliasing model. Do not use it where memory safety is a requirement. |
| "There's a community" | There is one author. Docs are mostly Chinese. This repository is the entry point; issues and PRs are welcome but do not expect a support team. |

## Host dependency

Being explicit, because "how much of this is Python" is the first question a
serious reader asks:

| Entry point | Python needed? | Notes |
| --- | --- | --- |
| `impor-fast.exe <script>` (cache hit) | No | Runs the compiled artifact in-process or overlays the process with it. |
| `impor-fast.exe <script>` (cache miss) | Yes | Invokes `python Impor.py build --dll` once to produce the artifact. |
| `impor.bat run` | Depends | Native fast path first, Python driver as fallback. |
| `imporc.cmd run/build` | No | Self-hosted compiler, native executable, no Python at runtime. Subset of the language. |
| GUI editor (`Impor编辑器.exe`, `ImporPortable.exe`) | Bundled runtime | Packaged with PyInstaller; no separate Python install, but it is a Python runtime. |

Removing the last Python dependency from `impor run` is tracked work, not a
finished claim.

## Repository layout

```
impor/            compiler core: lexer, parser, AST, backends, VM, LSP, editor
  native64.py     x86-64 AOT backend (ELF64 / PE32+)
  x64asm.py       x86-64 instruction encoder
  kern_rt.py      kernel-mode runtime (GDT/TSS/IDT/ISR frames)
tests/            conformance, sys, and kernel test suites
docs/             specs, design notes, capability matrix, release notes
tools/            build, release, verification and gate scripts
selfhost/         self-hosted compiler sources
site/             project website
```

## Building and testing

```
python Impor.py doctor              # environment self-check (18 items)
python tests/sys/run_elf_tests.py   # user-space ELF suite (23 cases, Linux)
python tests/kern/run_qemu.py       # kernel suite (9 cases, QEMU, Linux)
```

Kernel tests need `qemu-system-x86_64`; they run under TCG, no KVM required.

## License

MIT. See [LICENSE](LICENSE). Bundled third-party components and their licenses
are listed in [THIRD-PARTY.md](THIRD-PARTY.md).

## Language

Documentation is written in Chinese. English documentation is being added
starting with this file. If you want to help, translating `docs/语言规范.md`
is the highest-leverage contribution available.