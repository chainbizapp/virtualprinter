import socket

ESC = b'\x1b'
GS  = b'\x1d'

def esc_init():     return ESC + b'@'
def esc_align(n):   return ESC + b'a' + bytes([n])      # 0=left  1=center  2=right
def esc_bold(on):   return ESC + b'E' + bytes([1 if on else 0])
def esc_size(n):    return ESC + b'!' + bytes([n])       # 0x00=normal  0x30=2x

W = 42  # receipt character width

def row(left, right, width=W):
    """Fixed-width line: left text + right-aligned price."""
    gap = width - len(left) - len(right)
    return (left + ' ' * max(1, gap) + right).encode('utf-8') + b'\n'

DOTS = ('.' * W + '\n').encode('utf-8')

receipt = (
    esc_init() +

    # ── Logo (centered) ──────────────────────────────────────────
    esc_align(1) +
    b'[LOGO]\n' +

    # ── Shop name: double size + bold, centered ───────────────────
    esc_size(0x30) + esc_bold(True) +
    'Coffee Shop\n'.encode('utf-8') +
    esc_size(0x00) + esc_bold(False) +

    # ── Address & welcome (centered) ─────────────────────────────
    '23 Avenue, Brooklyn, New York, NY\n'.encode('utf-8') +
    '--Welcome to our shop--\n'.encode('utf-8') +
    b'\n' +

    # ── Employee / POS info (left) ────────────────────────────────
    esc_align(0) +
    'Employee: Andy\n'.encode('utf-8') +
    'POS: POS 1\n'.encode('utf-8') +
    DOTS +

    # ── Items ─────────────────────────────────────────────────────
    row('Berry cake', '$6.50') +
    b'1 x $6.50\n\n' +

    row('Coffee', '$3.00') +
    b'1 x $3.00\n\n' +

    row('Cookies', '$2.00') +
    b'1 x $2.00\n\n' +
    DOTS +

    # ── Total (bold) ──────────────────────────────────────────────
    esc_bold(True) +
    row('Total', '$11.50') +
    esc_bold(False) +
    b'\n' +

    row('VAT, 20%', '$1.92') +
    row('Card', '$11.50') +
    DOTS +

    # ── Footer (centered) ─────────────────────────────────────────
    esc_align(1) +
    'See you next time!\n'.encode('utf-8') +
    b'\n' +

    # ── Date + receipt number (left) ──────────────────────────────
    esc_align(0) +
    row('7/10/25 14:00', '#77-1074') +

    GS + b'V\x00'   # cut
)

with socket.create_connection(('localhost', 9100), timeout=3) as s:
    s.sendall(receipt)
    s.shutdown(socket.SHUT_WR)

print('Sent receipt')
