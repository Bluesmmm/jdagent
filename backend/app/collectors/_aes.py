# Pure-python AES-128-CBC used to decode Moka's public careers API.
# Validated against a real app.mokahr.com response.
_SBOX: list[int] = []


def _build_tables() -> None:
    if _SBOX:
        return
    # GF(2^8) log/antilog tables with generator 0x03.
    alog = [0] * 255
    seen = {}
    x = 1
    for i in range(255):
        alog[i] = x
        seen[x] = i
        x ^= (x << 1) ^ (0x11B if x & 0x80 else 0)
        x &= 0xFF
    box = [0] * 256
    for a in range(256):
        b = 0 if a == 0 else alog[(255 - seen[a]) % 255]
        # affine transform
        s = b ^ ((b << 1) | (b >> 7)) ^ ((b << 2) | (b >> 6)) ^ ((b << 3) | (b >> 5)) ^ ((b << 4) | (b >> 4))
        box[a] = (s ^ 0x63) & 0xFF
    _SBOX.extend(box)


def _gmul(a: int, b: int) -> int:
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        b >>= 1
        carry = a & 0x80
        a = (a << 1) & 0xFF
        if carry:
            a ^= 0x1B
    return p


def _expand_key(key: bytes) -> list[list[int]]:
    _build_tables()
    rcon = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]
    words = [list(key[i : i + 4]) for i in range(0, 16, 4)]
    for i in range(4, 44):
        t = list(words[i - 1])
        if i % 4 == 0:
            t = t[1:] + t[:1]  # RotWord
            t = [_SBOX[b] for b in t]  # SubWord
            t[0] ^= rcon[i // 4 - 1]
        words.append([words[i - 4][j] ^ t[j] for j in range(4)])
    return words


def _decrypt_block(block: bytes, round_keys: list[list[int]]) -> bytes:
    _build_tables()
    inv_sbox = [0] * 256
    for i, v in enumerate(_SBOX):
        inv_sbox[v] = i
    # state[r][c], column-major
    s = [[block[r + 4 * c] for c in range(4)] for r in range(4)]

    def add_round_key(rnd: int) -> None:
        for c in range(4):
            w = round_keys[4 * rnd + c]
            for r in range(4):
                s[r][c] ^= w[r]

    add_round_key(10)
    for rnd in range(9, 0, -1):
        # InvShiftRows: row r rotates right by r
        for r in range(1, 4):
            s[r] = s[r][-r:] + s[r][:-r]
        for r in range(4):
            for c in range(4):
                s[r][c] = inv_sbox[s[r][c]]
        add_round_key(rnd)
        # InvMixColumns
        for c in range(4):
            a = [s[r][c] for r in range(4)]
            for r in range(4):
                s[r][c] = (
                    _gmul(a[r % 4], 14)
                    ^ _gmul(a[(r + 1) % 4], 11)
                    ^ _gmul(a[(r + 2) % 4], 13)
                    ^ _gmul(a[(r + 3) % 4], 9)
                )
    for r in range(1, 4):
        s[r] = s[r][-r:] + s[r][:-r]
    for r in range(4):
        for c in range(4):
            s[r][c] = inv_sbox[s[r][c]]
    add_round_key(0)
    return bytes(s[r][c] for c in range(4) for r in range(4))


def aes_cbc_decrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """AES-CBC decrypt with PKCS#7 unpadding. key/iv must be 16 bytes."""
    if len(data) % 16 or not (len(key) in (16, 24, 32) and len(iv) == 16):
        raise ValueError("bad ciphertext/key/iv length")
    round_keys = _expand_key(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        chunk = data[i : i + 16]
        dec = _decrypt_block(chunk, round_keys)
        out.extend(bytes(a ^ b for a, b in zip(dec, prev)))
        prev = chunk
    pad = out[-1]
    if not 1 <= pad <= 16 or out[-pad:] != bytes([pad]) * pad:
        raise ValueError("bad PKCS7 padding")
    return bytes(out[:-pad])
