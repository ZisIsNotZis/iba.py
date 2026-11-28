# Release evidence

Evidence for this source snapshot, built on `674aaeb`.
Every command below was run on this machine, offline, with synthetic data only.

```bash
snapshot=$(mktemp -d "${IBA_TMP_BASE:-/var/tmp}/iba-clean.XXXXXXXX")
git archive HEAD | tar -x -C "$snapshot"
cd "$snapshot"
python3 -m unittest discover -s tests     # Ran 28 tests ... OK
python3 -m iba_py examples/sample.json -o t.dat
python3 -m iba_py t.dat -o t.json         # start time 2024-05-20 09:00:00, 0.2 s, 3 channels
```

## 1. Tests

`python3 -m unittest discover -s tests -v` on the clean extraction above. Result:
`Ran 28 tests ... OK`.

Covered by those tests: the real `python -m iba_py` entry point (10 cases), byte-level writer
output against a hand-assembled file, every truncation offset of a three-channel file, interval
values that must read back exactly, channel-block coverage, the documented 0.1.0 differences, and
the Analyzer-export comparison.

## 2. Truncation cannot be read as a complete file

Every prefix of eight different files — this writer's 3-channel, 2-chunk analog (40 kB), 2-chunk
digital (24 kB) and single-channel output, plus the four `tests/fixtures/legacy_*.dat` files written
by 0.1.0 — was fed to `dec()`:

```
3ch-mixed       len=   404  accepted cuts=[402, 403]  data hidden=[]
2chunks-analog  len= 40220  accepted cuts=[40218, 40219]  data hidden=[]
2chunks-digital len= 24242  accepted cuts=[24240, 24241]  data hidden=[]
one-channel     len=   214  accepted cuts=[212, 213]  data hidden=[]
legacy_analog   len=   349  accepted cuts=[347, 348]  data hidden=[]
legacy_digital  len=   238  accepted cuts=[236, 237]  data hidden=[]
legacy_leading_false_bug  len=314  accepted cuts=[]   data hidden=[]
legacy_mixed    len=   331  accepted cuts=[329, 330]  data hidden=[]
```

The only accepted cuts are the final two bytes (the trailing CRLF), and in every accepted case the
channels and samples are identical to the complete file: no truncated file can be reported as
success with missing data. Through the CLI, cutting inside the data section and cutting three bytes
before a chunk boundary both exit 1 and leave an existing output byte-for-byte unchanged:

```
mid.dat   exit=1  out=sentinel  msg=... DAT header offset outside file
edge.dat  exit=1  out=sentinel  msg=... DAT header offset outside file
```

A harder case — the three-channel header kept intact but the data of two channels cut away, so every
remaining chunk still points inside the shrunk data section — is refused, not returned as one
channel (here the cut leaves channel B's offset past the new header position):

```
partial.dat exit=1 out=sentinel msg=... channel 'B': chunk offset outside DAT data section
```

A cut that leaves every remaining block in bounds is caught by the coverage check, which requires
every byte before the header to belong to some channel. Cutting a two-channel file's header right
after the first `endchannel:` (cut 233 of 303) gives:

```
16 unreferenced byte(s) before the header (truncated file, or a layout this tool does not know)
```

It is raised as `UnsupportedFormatError`, not `FormatError`, because the reader cannot tell a file
cut at a channel boundary from a real layout that puts something else in those bytes. The
user-facing sentence names both possibilities rather than guessing. Anything the reader can prove
is corrupt (bad signature, broken chunk chain, wrong sample count, non-finite sample) is still a
plain `FormatError`.

## 3. Output differences from 0.1.0 are only the declared fixes

Same inputs written by `674aaeb` (0.1.0) and by this candidate. "this reader" is the candidate's
`dec`, "0.1.0 reader" is `674aaeb`'s `dec` reading 0.1.0's own output.

| input (exactly) | vs. 0.1.0 bytes | this reader | 0.1.0 reader on its own output |
|---|---|---|---|
| `{A:[1.5,2.5]}` / `{D:[true,false]}` / `{A:[1.0],D:[true]}` / 33 channels | identical | correct | correct |
| intervals `1`, `100`, `0.2`, `1.2345e-05`, `5e-07`, `1e-20` | identical | correct | correct |
| `{A:[1.0]*255}` | 221 → 216 bytes | 255 samples | 256 samples (one duplicated) |
| `{A:[1.0]*256}` | 221 → 221 bytes, **content differs** | 256 samples | 257 samples |
| `{A:[1,2,3],D:[false,true,false]}` | 310 → 320 bytes | correct | reads bogus floats, not booleans |
| `{D:[false,false,true]}` | 219 → 230 bytes | correct | reads floats, not booleans |
| `{Temperature °C:[1.0], Pump on:[true]}` | identical | full name | name cut to `Temperature` |
| begin `2024-05-20T09:00:00.123456`, `{a:[1.0]}` | 214 → 214 bytes, **content differs** | `09:00:00.123400` | `ValueError` on its own file |

Rows 3–6 are the 0.1.0 bugs: one duplicated sample at a 255-run boundary, and a wrong header offset
plus a bogus `typ:real` when a digital channel began with `False`. Note row 4: the size is unchanged
but the bytes are not — 0.1.0's own header claims one frame more than the user wrote, so "same size"
is not "same file". The last two rows are not writer regressions, but they differ from 0.1.0 in
content, so they are spelled out:

- **Channel names.** The bytes are the same as 0.1.0; the 0.1.0 *reader* cut a name at the first
  space, so a file with `Temperature °C` came back as `Temperature`. This reader keeps the whole
  name. A 0.1.0 user reopening such a file will see the full name, which is the intended outcome.
- **Sub-second start time is deliberately kept at 0.1 ms and is a forward-reading break.** 0.1.0
  always wrote `.0000` and parsed only the whole second, so it discarded fractions. This writer
  keeps them (`09:00:00.123456` is stored as `09:00:00.1234`); this reader returns
  `09:00:00.123400`; 0.1.0's reader raises `ValueError` on that file. That limit is accepted:
  silently rounding a timestamp to the second to stay readable by the old version would lose data
  the format can hold. There is no compatibility switch, and none is planned for this release.
  For a whole-second start time the `starttime` line is byte-identical to 0.1.0, so the forward-
  reading break only affects a file that actually carries a fraction.

## 4. Feedback paths users will hit

```bash
python -m iba_py bad.json -o out.json      # exit 1, out.json unchanged
python -m iba_py z.dat                     # exit 1: gzip-wrapped input is unsupported; extract the DAT first
python -m iba_py j.dat                     # exit 1: not a PDA2 DAT file (invalid signature)
python -m iba_py x.json -o x.json          # exit 1: input and output refer to the same file
python -m iba_py cut.dat -o keep.json      # exit 1: ... unreferenced byte(s) ... (truncated file, or a layout this tool does not know)
```

6 000 randomly mutated files produced only `ValueError` subclasses — no traceback, no hang; a separate
independent review ran 20 000 mutants of an earlier tree with the same result.

Every CLI input that exits 0 produces a file `dec()` reads back: 27 cases covering intervals from
`5e-324` to `1.8e308`, start times from year 1 to 9999 with and without fractions, names with
spaces, colons and non-ASCII characters, 1 to 65 channels, all-digital files, signed zero and the
largest float32. A 400 000-sample / 2 MB file also round-trips through the CLI with every value
equal at float32 precision.

## 5. Still unverified

Opening a generated `.dat` in a real ibaAnalyzer, and reading a file exported by it. No Analyzer or
official sample was available here, and iba AG's terms list third-party generated files separately
from the free standard functionality, so that check needs an environment where such a test is
permitted. `tools/verify_export.py` turns the Analyzer's CSV export into a pass/fail against the
source JSON. Until it is run, the writer is "a valid PDA2 3.2 RLE subset", not "opens in ibaAnalyzer".

Also unverified: whether `int16` analog samples exist and how they are packed (`typ:int16` is read
only for all-digital files), and whether real files may place unreferenced bytes, alignment padding
or trailer blocks in the data section — the reader reports those instead of guessing.
