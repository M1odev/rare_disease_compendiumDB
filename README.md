# Fact sheet automation

The generator keeps the existing scraping, AI content, template selection, and
PDF-template workflow, while treating layout as a constrained rendering step.

## Layout safeguards

- Every template has explicit text and image regions.
- Text regions include internal padding and a readable minimum font size.
- Wrapping splits unusually long medical terms instead of allowing them to
  escape a box.
- Content that cannot fit at the minimum size raises `LayoutError`, allowing
  generation to retry rather than silently producing unreadable output.
- Images preserve their source aspect ratio, are centered inside their slot,
  and are rejected if their calculated bounds escape the slot.
- A template rejects more images than it has assigned slots.

## Validation

Run the deterministic renderer tests without calling the AI services:

```powershell
python -m unittest discover -s . -p "test_*.py" -v
```

The tests render every supported template family with representative content,
check that each output is a single-page PDF, exercise long-word wrapping, and
verify that unusable text is rejected instead of being shrunk indefinitely.
