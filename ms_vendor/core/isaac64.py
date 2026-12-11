"""ISAAC-64 prefix decoder. Port of oliver-zch/wx-video-channel-download (MIT).

Only the first 128 KiB are transformed; values wrap as unsigned 64-bit words.
"""
MASK = (1 << 64) - 1


def _mix(v):
    a, b, c, d, e, f, g, h = v
    a = (a - e) & MASK; f ^= h >> 9; h = (h + a) & MASK
    b = (b - f) & MASK; g = (g ^ (a << 9)) & MASK; a = (a + b) & MASK
    c = (c - g) & MASK; h ^= b >> 23; b = (b + c) & MASK
    d = (d - h) & MASK; a = (a ^ (c << 15)) & MASK; c = (c + d) & MASK
    e = (e - a) & MASK; b ^= d >> 14; d = (d + e) & MASK
    f = (f - b) & MASK; c = (c ^ (e << 20)) & MASK; e = (e + f) & MASK
    g = (g - c) & MASK; d ^= f >> 17; f = (f + g) & MASK
    h = (h - d) & MASK; e = (e ^ (g << 14)) & MASK; g = (g + h) & MASK
    return [a, b, c, d, e, f, g, h]


def keystream(key, size=131072):
    if not 0 <= key <= MASK:
        raise ValueError('视频解密参数超出 64 位范围')
    seed = [key] + [0] * 255
    memory = [0] * 256
    values = [0x9e3779b97f4a7c13] * 8
    for _ in range(4):
        values = _mix(values)
    for source in (seed, memory):
        for i in range(0, 256, 8):
            values = _mix([(a + b) & MASK for a, b in zip(values, source[i:i + 8])])
            memory[i:i + 8] = values
    a = b = c = 0
    output = bytearray()
    while len(output) < size:
        c = (c + 1) & MASK
        b = (b + c) & MASK
        for i in range(256):
            x = memory[i]
            if i % 4 == 0:
                a = ~(a ^ (a << 21)) & MASK
            elif i % 4 == 1:
                a ^= a >> 5
            elif i % 4 == 2:
                a = (a ^ (a << 12)) & MASK
            else:
                a ^= a >> 33
            a = (a + memory[(i + 128) % 256]) & MASK
            y = (memory[(x >> 3) % 256] + a + b) & MASK
            memory[i] = y
            b = (memory[(y >> 11) % 256] + x) & MASK
            seed[i] = b
        for value in reversed(seed):
            output.extend(value.to_bytes(8, 'big'))
    return bytes(output[:size])


def decrypt_prefix(data, key):
    length = min(len(data), 131072)
    return bytes(a ^ b for a, b in zip(data[:length], keystream(key, length))) + data[length:]
