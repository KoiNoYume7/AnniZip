# AnniZip Roadmap to v1.0

> Status: **agreed scope**, 2026-12-09. Items still marked **⟨decide⟩**
> are smaller calls to settle when that milestone starts.

## Decisions

| Question | Decision |
|---|---|
| Platforms | Windows, Linux and macOS all supported; **Windows first** (developed and tested there first, others through CI) |
| Formats in 1.0 | **ZIP, split ZIP, tar** (plain tar in place, compressed tar copy only); 7z and encrypted ZIP are stretch goals |
| Distribution | **PyPI** (`pipx`), a **standalone Windows `.exe`**, and an optional **Explorer right-click entry** |
| License | **GPL-3.0-or-later**, © KoiNoYume7. Every source file carries the copyright header, enforced by a test |

## What v1.0 means

AnniZip 1.0 is a tool you can point at an archive that is too big to
extract normally, and **trust**: it never loses data, survives being
killed at any moment, and tells you up front whether it will fit.

Three promises carry into 1.x and are never broken afterwards:

1. **No data loss.** Nothing is released from an archive until the
   extracted copy is verified and on disk.
2. **Always resumable.** Any 1.x version can resume a journal written by
   any other 1.x version.
3. **Stable interface.** CLI commands, flags, exit codes and config keys
   only grow in 1.x, never change meaning.

## Guiding principles

- **Safety over speed over features.** A slower release that cannot eat
  data beats a fast one that might.
- **Engine first, then UI.** Every capability lands in the engine with
  tests, then in the CLI, then in the TUI.
- **Honest limits.** If a format or drive cannot be extracted in place
  safely, AnniZip says so and offers copy mode. It never guesses.
- **Each milestone ships.** Every 0.x release is usable on its own,
  with a CHANGELOG entry.

## Where we are

| Area | State |
|---|---|
| ZIP / ZIP64 inspection | ✅ path validation, duplicates, encryption and type checks |
| Planner | ✅ reverse-order simulation, safety reserve |
| Copy extraction | ✅ streaming, CRC-verified, no overwrites |
| In-place extraction | ✅ journaled, crash-safe, pause/resume |
| CLI | ✅ `inspect`, `plan`, `extract`, `resume` |
| TUI | ✅ Overview, Contents, Plan, Extract, Logs |
| Tests | 66, including injected crashes at every step phase |
| CI, packaging, license | ❌ none yet |
| Formats other than ZIP | ❌ |

---

## Milestones

Sizes are relative effort: **S** ≈ one focused session, **M** ≈ a few,
**L** ≈ many.

### v0.2 · Extract *(done, needs release)*

The work from this session.

- [ ] Bump version to 0.2.0, start `CHANGELOG.md`, commit, tag
- [ ] Add `.gitignore` (egg-info, `__pycache__`, `.venv`)
- [x] GPL-3.0 `LICENSE`, copyright headers in every file, header test

---

### v0.3 · Trust *(L, the most important milestone)* · ✅ implemented

> **Status:** everything below is built and tested locally on Windows.
> Still open: the "done when" bar, which needs CI on all three OSes
> and a long nightly campaign. Deviations from the plan:
> the fingerprint hashes the archive's first 64 KiB instead of mtime
> and central directory (both change during an in-place run); symlinks
> stay rejected; Unix permissions are kept without setuid/setgid/sticky.
>
> **Found by the ZIP64 tests:** saving the journal after every step was
> quadratic (70k entries never finished). The journal is now saved at
> most once a second and resume finds its place from the archive length.
> What remains is a per-file OS cost: 7-15 ms per file on Windows
> (rename and file creation, likely real-time antivirus), so 70k tiny
> files took 18 minutes in the test. That is v0.6's job (batching).

Goal: prove the destructive path is safe on real drives, under real
crashes, on every supported OS. Nothing new for users to click; the
point is to make what exists trustworthy.

**Testing**
- CI on GitHub Actions: Windows / Linux / macOS × Python 3.11–3.13
- **Real kill tests**: run an extraction in a subprocess, hard-kill it
  (`SIGKILL` / `TerminateProcess`) at random moments, resume, compare
  every byte. Today's crash tests raise exceptions; this kills the process.
- Property-based tests (Hypothesis): random archives × random crash
  points produce identical output after resume
- Fuzzing the inspector with mutated ZIPs: it must reject them with a
  clean error, never crash, never write outside the destination
- ZIP64 at scale: entries over 4 GiB and over 65,535 entries (marked
  `slow`, run nightly)

**Engine hardening**
- **Lock file**, so two AnniZip processes can never work on one archive
- **Archive fingerprint** in the journal (size, mtime, hash of the central
  directory), so a different archive with the same name is refused
- Journal checksum, schema version and a written compatibility policy
- **Disk full mid-write** (`ENOSPC`): delete the partial file, stop
  resumably, explain
- **Allocation-aware planning**: round sizes up to the drive's cluster
  size. A 1-byte file still uses 4 KiB, so 100k tiny files are badly
  underestimated today.
- Check that the local header name matches the central directory, not
  just the signature
- Windows: long paths (`\\?\`), retrying a rename when antivirus briefly
  locks the file
- File names: the UTF-8 flag, the Info-ZIP Unicode Path extra field,
  and a cp437 fallback
- Policy for symlinks and Unix permissions (today: rejected / ignored)
- Refuse in-place on drives that can't guarantee it: network shares
  (unreliable fsync) and FAT32 (4 GiB file limit)

**New command**
- `annizip test archive.zip`: verify every CRC without writing anything.
  Also a **Verify** button in the TUI.

**Done when:** a thousand random kill-and-resume runs on all three OSes
produce byte-identical output, and the fuzzer finds nothing in a long run.

---

### v0.4 · Browse *(M)*

Goal: work with *parts* of an archive, and stop typing paths.

- **Tree view** of the archive: folders with rolled-up sizes, sorting,
  filtering, multi-select
- **Extract selection** (copy mode)
  - ⟨decide⟩ In-place with a partial selection can only release space
    after the last unselected entry, so it saves little. Proposal: copy
    mode only for selections in 1.0.
- **Conflict policy**: skip / overwrite / keep both / ask, resolved
  *before* an in-place run starts
- **Folder picker** dialog for the destination (Textual `DirectoryTree`)
- **Preview** of a single entry (text, or hex for binaries) without
  extracting
- Fix the `ctrl+p` clash with Textual's command palette

---

### v0.5 · Formats *(L)*

Goal: the formats people actually have, with honest in-place support.

First, a **reader abstraction** in the engine: each format reports its
entries, opens an entry as a stream, and states whether it supports
in-place extraction and how.

| Format | Copy | In-place | How in-place works |
|---|---|---|---|
| ZIP / ZIP64 | ✅ | ✅ | truncate from the end (today) |
| Split ZIP (`.z01`… / `.001`…) | ✅ | ✅ | **delete each volume** once it is empty; the best fit of all |
| `.tar` (uncompressed) | ✅ | ✅ | scan headers once, then truncate from the end |
| `.tar.gz` / `.bz2` / `.xz` / `.zst` | ✅ | ❌ | one compressed stream, nothing to release early |
| `.7z` (optional `annizip[7z]`) | ✅ | ❌ | solid blocks |
| Encrypted ZIP (ZipCrypto, AES) | ✅ | ✅ | password prompt; AES needs an optional extra |
| RAR | ❌ | ❌ | proprietary, out of scope |

**Decided:** ZIP, split ZIP, plain tar and compressed tar are required
for 1.0; 7z and encrypted ZIP are stretch goals.

---

### v0.6 · Speed *(M)*

Goal: fast enough that safety costs little.

- **Benchmark suite**: one huge file, 100k tiny files, a mixed
  real-world set. Results tracked in CI.
- **Batched steps**: extract a run of small neighbouring entries, fsync
  them, then truncate and write the journal *once* per batch. Per-file
  fsync is the bottleneck on NTFS with many small files.
- Preallocate output files: less fragmentation, and running out of
  space is noticed before writing rather than halfway through
- Parallel decompression in copy mode (zlib, bz2 and lzma release the GIL)
- **Targets** (proposed):
  - copy mode within 1.25× of 7-Zip on one large file
  - in-place overhead under 15% versus copy for files of 1 MiB or more
  - 100k small files in-place under 2× the copy time

---

### v0.7 · Polish *(M)*

Goal: the TUI feels finished; the CLI is good for scripts.

**TUI**
- **Settings screen** and a config file (`%APPDATA%\annizip\config.toml`,
  XDG on Linux): default reserve, default mode, theme, confirmations
- **Recent archives** and an extraction history with results
- Help overlay (`?`) and command-palette commands (open, extract,
  resume, verify)
- Usable at 80×24: the sidebar collapses on narrow terminals
- Light theme, high-contrast theme, `NO_COLOR` support
- Bell or OS notification when a long extraction finishes
- Stretch: `annizip serve` runs the TUI in a browser via `textual-serve`

**CLI**
- `--json` output for every command, `--quiet`, documented exit codes
- A proper progress display with Rich
- Log files for post-mortems (rotating, in the app data folder)

---

### v0.8 · Ship *(M)*

Goal: someone who isn't us can install and use it.

- Public repository under **GPL-3.0-or-later** (license and headers are
  already in place)
- Release workflow: tag → tests → build → **PyPI** (trusted publishing),
  installable with `pipx install annizip`
- **Standalone Windows `.exe`** (PyInstaller or Nuitka), published
  through winget or Scoop. ⟨decide⟩ which bundler and package manager.
- **Explorer integration**: `annizip integrate --install` adds
  "Extract with AnniZip" to the right-click menu (per user, no admin
  rights, fully removable)
- Docs: a short site (mkdocs-material) covering the safety model, a FAQ
  and an animated demo; plus `CONTRIBUTING.md`

---

### v0.9 · Release candidate *(M)*

Goal: no surprises left.

- **Freeze** journal format v1, CLI flags and config keys
- **Real-world campaign**: large real archives (game assets, photo
  dumps, datasets) on SSD, HDD, USB stick (exFAT), and a drive
  unplugged mid-run
- Bug bash, triage, documentation review
- Upgrade test: a journal written by 0.9 resumes in 1.0

---

### v1.0 · Stable

Release checklist:
- [ ] All v0.3 trust criteria green on all OSes for two consecutive weeks
- [ ] Zero known data-loss bugs; zero open crash bugs
- [ ] Journal v1 compatibility documented and tested
- [ ] Performance targets met
- [ ] Installs cleanly from PyPI (and as a standalone exe, if chosen) on
      a fresh machine
- [ ] Docs cover every command and the safety model

---

## Beyond 1.0 (ideas parking lot)

- **Hole punching**: free space from the *front* of a file
  (`FSCTL_SET_ZERO_DATA` on Windows, `fallocate` on Linux,
  `F_PUNCHHOLE` on macOS). This would allow in-place extraction of
  `.tar.gz` and other streams, but a crash midway could not be resumed,
  because decompressor state can't be saved. Research only.
- **Remote archives**: list or extract single files from a ZIP at a URL
  using HTTP range requests, without downloading the whole thing
- Creating archives (`annizip pack`)
- Damaged-archive recovery (scan local headers when the central
  directory is broken)
- Nested archives: extract the inner archive in place as well

## Out of scope

RAR · archive formats that need proprietary tools · cloud storage APIs ·
a non-terminal GUI (the browser mode via `textual-serve` covers most of
that need)

## Risks

| Risk | Mitigation |
|---|---|
| A rare crash window corrupts user data | v0.3 kill tests + fuzzing before any feature work |
| OS or file-system fsync semantics differ | per-OS CI; refuse in-place on network and FAT drives |
| Python is too slow for 100k-file archives | batching (v0.6); a native helper only if the targets are missed |
| Scope creep from formats | reader abstraction first; formats are additive and optional |
| Breaking changes in Textual | pin `textual<2`, upgrade deliberately once per milestone |
