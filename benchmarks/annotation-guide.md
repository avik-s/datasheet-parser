# real-data annotation guide

`manifest.jsonl` is the frozen label source. The 30 real PDFs are kept
outside Git under `benchmarks/datasets/`; each manifest row pins the vendor URL,
edition or revision, local file SHA-256, selected part, field value, printed
unit, PDF page, short source quote, and part identity. `scripts/fetch_benchmark_data.py`
downloads missing PDFs and rejects a changed hash. `scripts/validate_benchmark_dataset.py`
checks hashes, source citations, target counts, and split isolation before any
benchmark or provider call.

The real benchmark has 10 motors, 10 actuators, and 10 sensors. It uses four
development and six holdout documents per category. Every manufacturer and
template family appears in only one split. Models, prompt, routing settings,
ground truth, and manifest hash must be recorded before a holdout prediction.
Do not edit holdout labels after reading model output; if a label error is
found, record the correction and rerun every arm against the corrected frozen
manifest.

For each document, annotate four to six fields that can be checked directly.
Present values use the printed unit and quote a short exact substring from the
specified source page. The scorer converts units using the schema's unit table.
For a null label, add `absent_reason`; use null when the document does not give
one selected scalar for a configurable family or does not define that field.
Do not infer a nominal voltage from a range, a fixed output rate from
configurable conversion modes (even when a register setting is marked as the
default), or a length/width/height from an unlabeled multi-axis drawing.
For a selectable stroke range, annotate `stroke_min` and `stroke_max` from the
printed range. Use `stroke` only when one scalar stroke is selected for the
part. For force, label the published maximum dynamic load; retain the original
pound-force unit when that is what the source prints.

The separate `scan-fixture.json` describes a genuine raster scan of a public
Motorola/Freescale MPX5700 datasheet page. It is not a 31st benchmark document
and is not part of the frozen train/holdout score. `scripts/prepare_scan_fixture.py`
recreates the one-page image-only PDF and checks both source and derivative
hashes. The source and derivative are not redistributed in Git.

## Reproduction

```sh
python scripts/fetch_benchmark_data.py
python scripts/validate_benchmark_dataset.py
python scripts/prepare_scan_fixture.py
```

The holdout remains untouched during development runs. Keep all result files
with the manifest SHA-256, commit, model ID, provider-reported charges, route
limits, and split name so another run can reproduce the same comparison.

## Corrections made after the first holdout score

The first score exposed three annotation issues and one extraction issue. The
following corrections were recorded before rescoring every benchmark arm:

- `timotion-ta2`: the datasheet gives different operating temperature ranges
  below and above a 500 N load, and the selected family has no selected load.
  Both temperature labels are therefore null with an explanation. The force
  and stroke labels use the printed family name, `TA2 series`.
- `timotion-ta16`: the source identifies the selected family as `TA16 series`;
  all four present labels now use that exact part identity.
- `ti-tmp102`: the selected output rate remains null because the register can
  select four conversion modes. The printed default setting does not define a
  fixed output rate for an unspecified device configuration.
- `ti-tmp102`: the printed 400 kHz and 2.85 MHz values are SCL bus clock rates,
  not sensor output frequency. A text layout split the SCL context across PDF
  lines and exposed a native table value, so the frequency filter now checks
  nearby lines and native table rows before accepting a candidate.
- The four FAULHABER development records now select the complete part formed
  by the shared model prefix and the column suffix (for example,
  `2342S024CR`). The shorter suffix appeared in the PDF but did not uniquely
  identify the fully bound native table cell.
- The six Maxon holdout motor records now name the winding that produced the
  labeled values (for example, `DCX 6 M winding 1.5 V`). The earlier family-only
  selection was ambiguous across multiple voltage columns, which made exact
  winding values impossible to score fairly. Each corrected selection was
  checked against the printed voltage, current, torque, and speed column.
- The six actuator holdout records now score both endpoints of each printed
  stroke range. The four Progressive labels use their documented 1-to-40 inch
  range; the TiMOTION labels retain the 20-to-1000 mm and 20-to-600 mm ranges.
  The previous one-endpoint `stroke` labels were replaced, and irrelevant
  absent-height labels were removed so the records still cover six fields.
- The Honeywell HSC `001GA` temperature citations now use the dual-unit
  operating-temperature row on page 6, and its pressure-range labels are tied
  to the `001GA` ordering-code row on page 10. LPS22HH temperature citations
  now use the dedicated operating-range row on page 9.

These corrections changed the manifest hash. Regenerate every holdout arm
against the corrected manifest before reporting results, and keep older reports
as historical diagnostics with their original hash.
