# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Running the Emulator

```bash
# Run the basic emulator
python3 printer_emulator.py

# Run the advanced emulator (with image/logo support)
python3 printer_emulator_step4.py

# Via the dev script (runs the basic version)
./start_dev.sh
```

## Testing

Send test data to the running emulator (requires the emulator to already be listening on port 9100):

```bash
python3 test_print.py
```

## Dependencies

- `PyQt6` — GUI framework
- `Pillow` — image processing for ESC/POS bitmap parsing (step4 only)

Install with: `pip install PyQt6 Pillow`

## Architecture

The emulator is a PyQt6 desktop app with a background TCP socket server. The two files represent two iterations:

- **`printer_emulator.py`** — Basic version: receives raw ESC/POS bytes, strips control sequences, displays plain text in a `QTextEdit`.
- **`printer_emulator_step4.py`** — Advanced version: also parses GS v 0 raster bitmap image commands, saves them as PNGs under `received_images/`, and renders them inline in the preview using `QTextEdit` with rich text. Also handles a `[LOGO]` token in data to insert `logo.png`.

### Thread safety pattern

The TCP server runs in a daemon thread (`server_loop`). GUI updates must happen on the main thread. The bridge is `PrinterSignal(QObject)`, which holds `pyqtSignal` attributes. The socket thread calls `self.signal.received.emit(text)` (or `received_text`/`received_image` in step4), and Qt dispatches this safely to the connected slot on the GUI thread.

### ESC/POS handling

- `clean_escpos(data: bytes) -> str` — strips known ESC/POS control byte sequences (init, bold on/off, alignment, cut) and decodes remaining bytes as UTF-8.
- `extract_gs_v0_images(data: bytes)` (step4) — scans for `1D 76 30` (GS v 0) raster image commands, extracts the bitmap, converts it to a 1-bit PIL `Image`, saves it as PNG, and returns the cleaned byte stream plus a list of saved image paths.

### Network

Listens on `0.0.0.0:9100` (standard ESC/POS TCP port). Each connection is handled inline in `server_loop` with a 1-second socket timeout to detect end-of-transmission. All data from a single connection is buffered before processing.
