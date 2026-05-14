import sys
import re
import socket
import subprocess
import threading
import html as html_module
from datetime import datetime
from pathlib import Path
from PIL import Image

SOUND_FILE = Path(__file__).parent / "printing.mp3"


def play_print_sound():
    if SOUND_FILE.exists():
        subprocess.Popen(["afplay", str(SOUND_FILE)])

from PyQt6.QtCore import pyqtSignal, QObject, Qt
from PyQt6.QtGui import QFont, QPixmap, QTextCursor
from PyQt6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QTextEdit, QPushButton
)

HOST = "0.0.0.0"
PORT = 9100
LOGO_FILE = "logo.png"


class PrinterSignal(QObject):
    received_text = pyqtSignal(str)
    received_image = pyqtSignal(str)
    received_status = pyqtSignal(str)


def extract_escstar_images(data: bytes):
    """Extract ESC * (bit-image) commands.

    Many POS apps rasterize non-Latin text (Thai, CJK, etc.) into ESC *
    bit-image bands because the printer's built-in font has no glyphs for
    those scripts. Each ESC * command prints one horizontal band of dots;
    consecutive bands (separated by LF / line-feed control bytes) are
    stacked vertically into a single PNG so the receipt is readable.

    Returns (cleaned_data_with_escstar_removed, list_of_image_paths).
    """
    images = []
    cleaned = bytearray()
    pending = []  # list of (cols, mode, raw_band_bytes)

    def flush_pending():
        if not pending:
            return
        max_cols = max(p[0] for p in pending)
        total_h = sum(24 if p[1] in (32, 33) else 8 for p in pending)
        img = Image.new("1", (max_cols, total_h), 1)
        pixels = img.load()
        y_off = 0
        for cols, m, raw in pending:
            height = 24 if m in (32, 33) else 8
            bytes_per_col = 3 if m in (32, 33) else 1
            for col in range(cols):
                for rb in range(bytes_per_col):
                    idx = col * bytes_per_col + rb
                    if idx >= len(raw):
                        break
                    b = raw[idx]
                    for bit in range(8):
                        y = y_off + rb * 8 + bit
                        if y >= y_off + height:
                            break
                        if b & (0x80 >> bit):
                            pixels[col, y] = 0
            y_off += height

        output_dir = Path("received_images")
        output_dir.mkdir(exist_ok=True)
        filename = output_dir / f"escstar_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
        img.convert("RGB").save(filename)
        images.append(str(filename))
        pending.clear()

    i = 0
    n = len(data)
    while i < n:
        if i + 4 < n and data[i] == 0x1B and data[i + 1] == 0x2A:
            m = data[i + 2]
            if m in (0, 1, 32, 33):
                cols = data[i + 3] + data[i + 4] * 256
                bytes_per_col = 3 if m in (32, 33) else 1
                start = i + 5
                end = start + cols * bytes_per_col
                if end <= n:
                    pending.append((cols, m, bytes(data[start:end])))
                    i = end
                    continue
        # Keep LF/CR between bands without flushing — they just advance to the
        # next stacked row. Any other byte flushes the pending stack and is
        # passed through for the text/command parser.
        if pending and data[i] in (0x0A, 0x0D):
            i += 1
            continue
        if pending:
            flush_pending()
        cleaned.append(data[i])
        i += 1

    flush_pending()
    return bytes(cleaned), images


def extract_gs_v0_images(data: bytes):
    """
    Basic ESC/POS image parser for GS v 0 command:
    1D 76 30 m xL xH yL yH [image data]
    """
    images = []
    cleaned = bytearray()

    i = 0
    while i < len(data):
        if i + 8 < len(data) and data[i:i+3] == b"\x1d\x76\x30":
            xL = data[i+4]
            xH = data[i+5]
            yL = data[i+6]
            yH = data[i+7]

            width_bytes = xL + (xH * 256)
            height = yL + (yH * 256)
            image_data_len = width_bytes * height

            start = i + 8
            end = start + image_data_len

            if end <= len(data):
                raw = data[start:end]
                img_path = save_escpos_bitmap(raw, width_bytes, height)
                images.append(img_path)
                i = end
                continue

        cleaned.append(data[i])
        i += 1

    return bytes(cleaned), images


def save_escpos_bitmap(raw: bytes, width_bytes: int, height: int) -> str:
    width_px = width_bytes * 8
    img = Image.new("1", (width_px, height), 1)

    pixels = img.load()

    index = 0
    for y in range(height):
        for xb in range(width_bytes):
            if index >= len(raw):
                break

            b = raw[index]
            index += 1

            for bit in range(8):
                x = xb * 8 + bit
                is_black = b & (0x80 >> bit)
                pixels[x, y] = 0 if is_black else 1

    output_dir = Path("received_images")
    output_dir.mkdir(exist_ok=True)

    filename = output_dir / f"image_{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}.png"
    img.convert("RGB").save(filename)

    return str(filename)


RECEIPT_WIDTH = 42  # characters wide for standard 80 mm paper

# Matches contiguous runs of Thai characters (U+0E00–U+0E7F).
_THAI_RE = re.compile(r'([฀-๿]+)')
_THAI_FONT_STACK = (
    "Thonburi,'Sukhumvit Set',Tahoma,'Leelawadee UI',Silom,sans-serif"
)

def _wrap_thai(escaped_html: str) -> str:
    """Wrap Thai character runs in a span that forces a Thai-capable font.

    QTextEdit's per-glyph font fallback isn't reliable when the <pre> tag's
    primary CSS font-family (Courier New) lacks Thai glyphs — the glyphs come
    back as tofu. Wrapping each Thai run in an explicit span fixes that while
    keeping ASCII in the monospace font for receipt alignment.
    """
    if not escaped_html:
        return escaped_html
    return _THAI_RE.sub(
        lambda m: f'<span style="font-family:{_THAI_FONT_STACK};">{m.group(1)}</span>',
        escaped_html,
    )


def escpos_to_html(data: bytes) -> str:
    """Convert ESC/POS bytes to HTML, rendering bold and alignment commands."""
    lines_html = []
    line_bytes = bytearray()
    bold = False
    align = 'left'
    big = False

    def flush_line():
        raw = bytes(line_bytes)
        line_bytes.clear()
        encoding_used = 'utf-8'
        try:
            text = raw.decode('utf-8').rstrip('\r')
            if any(b >= 0xA0 for b in raw) and not any('฀' <= c <= '๿' for c in text):
                text = raw.decode('cp874', errors='replace').rstrip('\r')
                encoding_used = 'cp874'
        except UnicodeDecodeError:
            text = raw.decode('cp874', errors='replace').rstrip('\r')
            encoding_used = 'cp874'
        if raw:
            print(f"[flush_line] raw={raw.hex()} enc={encoding_used} text={repr(text)}", flush=True)

        # Apply alignment via space padding (works inside a single <pre> block)
        if text and align == 'center':
            pad = max(0, (RECEIPT_WIDTH - len(text)) // 2)
            text = ' ' * pad + text
        elif text and align == 'right':
            pad = max(0, RECEIPT_WIDTH - len(text))
            text = ' ' * pad + text

        escaped = html_module.escape(text) if text else ''
        if escaped:
            escaped = _wrap_thai(escaped)
        if big and escaped:
            escaped = f'<span style="font-size:20px;">{escaped}</span>'
        if bold and escaped:
            escaped = f'<b>{escaped}</b>'
        return escaped  # empty string for blank lines

    i = 0
    n = len(data)
    while i < n:
        b = data[i]

        if b == 0x1b and i + 1 < n:
            cmd = data[i + 1]
            if cmd == 0x40:                        # ESC @ init
                bold = False; align = 'left'; big = False
                i += 2
            elif cmd == 0x61 and i + 2 < n:        # ESC a n  alignment
                v = data[i + 2]
                if v >= 0x30:
                    v -= 0x30
                align = ('left', 'center', 'right')[v] if v < 3 else 'left'
                i += 3
            elif cmd == 0x45 and i + 2 < n:        # ESC E n  bold
                bold = bool(data[i + 2])
                i += 3
            elif cmd == 0x21 and i + 2 < n:        # ESC ! n  print mode
                big = bool(data[i + 2] & 0x30)
                i += 3
            elif cmd == 0x24 and i + 3 < n:        # ESC $ nL nH
                i += 4
            elif cmd == 0x33 and i + 2 < n:        # ESC 3 n
                i += 3
            elif cmd == 0x32:                       # ESC 2
                i += 2
            elif cmd == 0x4d and i + 2 < n:        # ESC M n
                i += 3
            elif cmd == 0x20 and i + 2 < n:        # ESC SP n     right-space amount
                i += 3
            elif cmd == 0x25 and i + 2 < n:        # ESC % n      user-defined chars on/off
                i += 3
            elif cmd == 0x2d and i + 2 < n:        # ESC - n      underline
                i += 3
            elif cmd == 0x3d and i + 2 < n:        # ESC = n      select peripheral device
                i += 3
            elif cmd == 0x47 and i + 2 < n:        # ESC G n      double-strike
                i += 3
            elif cmd == 0x4a and i + 2 < n:        # ESC J n      print and feed n dots
                i += 3
            elif cmd == 0x54 and i + 2 < n:        # ESC T n      print direction
                i += 3
            elif cmd == 0x56 and i + 2 < n:        # ESC V n      rotate 90°
                i += 3
            elif cmd == 0x5c and i + 3 < n:        # ESC \ nL nH  set relative position
                i += 4
            elif cmd == 0x5f and i + 2 < n:        # ESC _ n      overline
                i += 3
            elif cmd == 0x69:                       # ESC i        full cut
                i += 2
            elif cmd == 0x6a and i + 2 < n:        # ESC j n      paper feed reverse
                i += 3
            elif cmd == 0x6d:                       # ESC m        partial cut
                i += 2
            elif cmd == 0x6e and i + 2 < n:        # ESC n n      ??
                i += 3
            elif cmd == 0x73:                       # ESC s        sleep
                i += 2
            elif cmd == 0x75 and i + 2 < n:        # ESC u n      transmit peripheral status
                i += 3
            elif cmd == 0x64 and i + 2 < n:        # ESC d n      feed n lines
                i += 3
            elif cmd == 0x74 and i + 2 < n:        # ESC t n      character code table
                i += 3
            elif cmd == 0x52 and i + 2 < n:        # ESC R n      international char set
                i += 3
            elif cmd == 0x7b and i + 2 < n:        # ESC { n      upside-down mode
                i += 3
            elif cmd == 0x72 and i + 2 < n:        # ESC r n      select print color
                i += 3
            elif cmd == 0x6c and i + 2 < n:        # ESC l n      left margin chars
                i += 3
            elif cmd == 0x2a:                       # ESC * m nL nH [data]  bit-image
                if i + 4 >= n:
                    i += 2
                else:
                    m    = data[i + 2]
                    nL   = data[i + 3]
                    nH   = data[i + 4]
                    cols = nL + nH * 256
                    # 24-dot modes (32/33) need 3 bytes/col; 8-dot modes need 1
                    bytes_per_col = 3 if m in (32, 33) else 1
                    end  = i + 5 + cols * bytes_per_col
                    if i < 20:  # log first occurrence so we can verify the values
                        print(f"[ESC *] m={m}(0x{m:02X}) nL={nL} nH={nH} cols={cols} bpc={bytes_per_col} end={end} total={n}")
                    i = min(end, n)  # never overshoot past end of data
            elif cmd == 0x70 and i + 4 < n:        # ESC p m t1 t2  cash drawer pulse
                i += 5
            else:
                print(f"[ESC/POS] unhandled ESC 0x{cmd:02X} ('{chr(cmd) if 0x20 <= cmd < 0x7f else '?'}') at offset {i}")
                i += 2

        elif b == 0x1d and i + 1 < n:
            cmd = data[i + 1]
            if cmd == 0x56 and i + 2 < n:          # GS V  cut
                i += 3
            elif cmd == 0x21 and i + 2 < n:        # GS !  char size
                big = bool(data[i + 2] & 0xF0)
                i += 3
            elif cmd == 0x61 and i + 2 < n:        # GS a n  auto status back
                i += 3
            elif cmd == 0x62 and i + 2 < n:        # GS b n  smoothing
                i += 3
            elif cmd == 0x48 and i + 2 < n:        # GS H n  HRI char position
                i += 3
            elif cmd == 0x66 and i + 2 < n:        # GS f n  HRI font
                i += 3
            elif cmd == 0x68 and i + 2 < n:        # GS h n  barcode height
                i += 3
            elif cmd == 0x77 and i + 2 < n:        # GS w n  barcode module width
                i += 3
            elif cmd == 0x72 and i + 2 < n:        # GS r n  transmit status
                i += 3
            elif cmd == 0x4c and i + 3 < n:        # GS L nL nH  left margin
                i += 4
            elif cmd == 0x57 and i + 3 < n:        # GS W nL nH  print area width
                i += 4
            elif cmd == 0x76 and i + 7 < n and data[i + 2] == 0x30:
                xL, xH = data[i + 4], data[i + 5]
                yL, yH = data[i + 6], data[i + 7]
                i += 8 + (xL + xH * 256) * (yL + yH * 256)
            else:
                print(f"[ESC/POS] unhandled GS 0x{cmd:02X} ('{chr(cmd) if 0x20 <= cmd < 0x7f else '?'}') at offset {i}")
                i += 2

        elif b == 0x1c and i + 1 < n:               # FS  (Kanji / multi-byte char family)
            cmd = data[i + 1]
            if cmd == 0x2e:                          # FS .   cancel Kanji mode
                i += 2
            elif cmd == 0x26:                        # FS &   select Kanji mode
                i += 2
            elif cmd == 0x21 and i + 2 < n:          # FS ! n   Kanji print mode
                i += 3
            elif cmd == 0x43 and i + 2 < n:          # FS C n   Kanji code system
                i += 3
            elif cmd == 0x53 and i + 3 < n:          # FS S n1 n2  Kanji spacing
                i += 4
            elif cmd == 0x57 and i + 2 < n:          # FS W n   Kanji 4x size on/off
                i += 3
            elif cmd == 0x33 and i + 2 < n:          # FS 3 n   Kanji line spacing
                i += 3
            elif cmd == 0x70 and i + 3 < n:          # FS p n m   print NV bit-image
                i += 4
            else:
                print(f"[ESC/POS] unhandled FS 0x{cmd:02X} ('{chr(cmd) if 0x20 <= cmd < 0x7f else '?'}') at offset {i}")
                i += 2

        elif b == 0x0a:                             # LF
            lines_html.append(flush_line())
            i += 1
        elif b == 0x0d:                             # CR
            i += 1
        elif b < 0x20:                              # other control chars
            i += 1
        else:
            line_bytes.append(b)
            i += 1

    if line_bytes:
        lines_html.append(flush_line())

    if not any(lines_html):
        return ''
    fam = '"Courier New",Thonburi,Tahoma,"Leelawadee UI",monospace'
    inner = '<br>'.join(lines_html)
    return f'<pre style="font-family:{fam};font-size:15px;margin:0;padding:0;">{inner}</pre>'


class PrinterEmulator(QWidget):
    def __init__(self):
        super().__init__()

        self.signal = PrinterSignal()
        self.signal.received_text.connect(self.append_receipt)
        self.signal.received_image.connect(self.append_image)
        self.signal.received_status.connect(self.update_status)

        self.setWindowTitle("Mac Printer Emulator - Step 4")
        self.resize(600, 800)

        layout = QVBoxLayout()

        title = QLabel("Virtual Receipt Printer")
        title.setStyleSheet("font-size: 22px; font-weight: bold;")
        layout.addWidget(title)

        self.status = QLabel(f"Listening on port {PORT}")
        self.status.setStyleSheet("color: green; font-size: 14px;")
        layout.addWidget(self.status)

        self.preview = QTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAcceptRichText(True)

        # Use Qt-native font fallback so Thai glyphs are substituted by the OS
        # (CSS font-family stacks in <pre> tags do not reliably trigger glyph fallback)
        preview_font = QFont()
        preview_font.setFamilies(["Courier New", "Thonburi", "Tahoma", "Leelawadee UI"])
        preview_font.setPointSize(11)
        self.preview.setFont(preview_font)

        self.preview.setHtml("<b>Ready...</b> &nbsp; <span style='color:#aaa'>ทดสอบภาษาไทย</span>")
        self.preview.setStyleSheet("""
            QTextEdit {
                background-color: white;
                color: black;
                font-size: 15px;
                border: 1px solid #999;
                padding: 10px;
            }
        """)
        layout.addWidget(self.preview)

        button_layout = QHBoxLayout()

        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.clear_receipt)
        button_layout.addWidget(clear_btn)

        save_btn = QPushButton("Save TXT")
        save_btn.clicked.connect(self.save_receipt)
        button_layout.addWidget(save_btn)

        layout.addLayout(button_layout)
        self.setLayout(layout)

        self.start_server()

    def update_status(self, msg: str):
        self.status.setText(msg)
        self.status.setStyleSheet("color: blue; font-size: 14px;")

    def clear_receipt(self):
        self.preview.setHtml("<b>Ready...</b> &nbsp; <span style='color:#aaa'>ทดสอบภาษาไทย</span>")

    def save_receipt(self):
        filename = f"receipt_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"

        with open(filename, "w", encoding="utf-8") as f:
            f.write(self.preview.toPlainText())

        self.status.setText(f"Saved: {filename}")
        self.status.setStyleSheet("color: blue; font-size: 14px;")

    def append_receipt(self, html_text: str):
        cursor = self.preview.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertHtml(html_text)
        self.preview.moveCursor(QTextCursor.MoveOperation.End)

    def append_image(self, image_path: str):
        cursor = self.preview.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)

        pixmap = QPixmap(image_path)
        if pixmap.isNull():
            cursor.insertText(f"\n[Cannot load image: {image_path}]\n")
            return

        image = pixmap.scaledToWidth(
            480,
            Qt.TransformationMode.SmoothTransformation
        ).toImage()

        cursor.insertImage(image)
        cursor.insertText("\n")

        self.preview.moveCursor(QTextCursor.MoveOperation.End)

    def start_server(self):
        thread = threading.Thread(target=self.server_loop, daemon=True)
        thread.start()

    def server_loop(self):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind((HOST, PORT))
        server.listen(5)

        print(f"Listening on {HOST}:{PORT}")

        while True:
            conn, addr = server.accept()
            print(f"Connected from {addr}")

            conn.settimeout(1.0)
            data = b""

            try:
                while True:
                    packet = conn.recv(4096)
                    if not packet:
                        break
                    data += packet

            except socket.timeout:
                pass

            finally:
                conn.close()

            # Hex dump — printed to terminal only (run emulator from terminal to see)
            hex_rows = []
            for off in range(0, len(data), 16):
                chunk = data[off:off+16]
                hex_part = " ".join(f"{b:02X}" for b in chunk)
                asc_part = "".join(chr(b) if 0x20 <= b < 0x7f else "." for b in chunk)
                hex_rows.append(f"  {off:04X}  {hex_part:<47}  {asc_part}")
            print("RAW DATA (%d bytes):\n%s" % (len(data), "\n".join(hex_rows)))

            self.signal.received_status.emit(f"Received {len(data)} bytes")
            play_print_sound()

            try:
                cleaned_data, gs_images = extract_gs_v0_images(data)
                cleaned_data, star_images = extract_escstar_images(cleaned_data)
                images = gs_images + star_images
                print(
                    f"[server_loop] extracted images: gs_v0={len(gs_images)} "
                    f"esc_star={len(star_images)} remaining_bytes={len(cleaned_data)}"
                )

                logo_token = b'[LOGO]'
                if logo_token in cleaned_data:
                    parts = cleaned_data.split(logo_token)
                    for idx, part in enumerate(parts):
                        html_text = escpos_to_html(part)
                        print(f"[server_loop] html chunk {idx}: {repr(html_text[:120])}", flush=True)
                        if html_text:
                            self.signal.received_text.emit(html_text)
                        if idx < len(parts) - 1:
                            self.signal.received_image.emit(LOGO_FILE)
                else:
                    html_text = escpos_to_html(cleaned_data)
                    print(f"[server_loop] html_text: {repr(html_text[:200])}", flush=True)
                    if html_text:
                        self.signal.received_text.emit(html_text)

                for img in images:
                    self.signal.received_image.emit(img)

            except Exception:
                import traceback
                traceback.print_exc()


if __name__ == "__main__":
    app = QApplication(sys.argv)

    window = PrinterEmulator()
    window.show()

    sys.exit(app.exec())
