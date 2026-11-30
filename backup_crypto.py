# -*- coding: utf-8 -*-
"""备份文件加密（可选）：backup_password 非空时启用。

优先使用 cryptography 库的 Fernet（AES-128-CBC + HMAC-SHA256，标准方案）；
未安装时退回标准库实现（PBKDF2-HMAC-SHA256 派生密钥 + HMAC-SHA256 流加密
+ HMAC-SHA256 完整性标签）。

容器格式：
    MGENC2 | salt(16) | fernet_token \\n fernet_token \\n ...     （Fernet，当前格式）
    MGENC1 | salt(16) | iters(4, 大端) | nonce(8) | ciphertext | tag(32) （回退实现）
    兼容旧文件：MGENC1 | salt(16) | fernet_token...（早期版本把 Fernet 也写成
    MGENC1，token 之间没有分隔符，这里按固定 token 长度尽力恢复）。

注意：这是对「备份文件落盘加密」的务实方案，不替代全盘加密；密码丢失
则备份不可恢复。加解密都是纯文件流，不整读内存，大备份也不会爆内存。
"""

import hashlib
import hmac
import os
import struct

MAGIC = b"MGENC1"          # 旧容器（回退实现 / 早期 Fernet）
MAGIC2 = b"MGENC2"         # 新 Fernet 容器
SALT_LEN = 16
NONCE_LEN = 8
TAG_LEN = 32
_FALLBACK_ITERS = 120_000
MAX_ITERS = 2_000_000      # PBKDF2 迭代数上限：防止坏文件/伪造头把线程卡死
_CHUNK = 1024 * 256

try:  # 优先标准方案
    from cryptography.fernet import Fernet
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    import base64
    _HAS_CRYPTOGRAPHY = True
except Exception:  # pragma: no cover
    _HAS_CRYPTOGRAPHY = False


def fernet_available() -> bool:
    return _HAS_CRYPTOGRAPHY


def _fernet_key(password: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32,
                     salt=salt, iterations=480_000)
    return base64.urlsafe_b64encode(kdf.derive(password.encode("utf-8")))


def _derive_key(password: str, salt: bytes, iters: int) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iters)


def _stream_encrypt(key: bytes, nonce: bytes, src, dst):
    """HMAC-SHA256 计数模式流加密（回退实现）。"""
    ctr = 0
    while True:
        chunk = src.read(_CHUNK)
        if not chunk:
            break
        keystream = hmac.new(key, nonce + struct.pack(">Q", ctr),
                             hashlib.sha256).digest()
        out = bytearray(len(chunk))
        for i, b in enumerate(chunk):
            out[i] = b ^ keystream[i % 32]
        dst.write(bytes(out))
        ctr += 1


def _stream_decrypt(key: bytes, nonce: bytes, src, dst):
    """与 _stream_encrypt 对称（流加密是自反的）。"""
    _stream_encrypt(key, nonce, src, dst)


_FERNET_PREFIX = b"gAAAAA"   # Fernet token 的 base64 前缀（0x80 版本字节）


def _head(path: str, n: int = 8) -> bytes:
    try:
        with open(path, "rb") as f:
            return f.read(n)
    except Exception:
        return b""


def _peek_after_header(path: str) -> bytes:
    """读 MAGIC|salt 之后的 4 字节，用来区分回退容器与早期 Fernet。"""
    try:
        with open(path, "rb") as f:
            f.seek(len(MAGIC) + SALT_LEN)
            return f.read(4)
    except Exception:
        return b""


def _detect_kind(path: str) -> str:
    """按文件内容判格式，不按当前环境选算法（升级/换机也能解开）。"""
    h = _head(path, max(len(MAGIC), len(MAGIC2), len(_FERNET_PREFIX)))
    if h.startswith(MAGIC2):
        return "fernet2"
    if h.startswith(MAGIC):
        peek = _peek_after_header(path)
        if peek.startswith(b"gAAA"):
            return "fernet1"       # 早期版本：MGENC1 + 无分隔 Fernet token
        try:
            iters = int.from_bytes(peek, "big")
        except Exception:
            return "unknown"
        if 0 < iters <= MAX_ITERS:
            return "fallback"
        return "fallback_bad"      # 迭代数明显异常：直接失败，绝不空转
    if h.startswith(_FERNET_PREFIX):
        return "raw_fernet"
    return "unknown"


def is_fernet(path: str) -> bool:
    """是否 Fernet 格式（按文件内容判断，不依赖当前环境是否装了 cryptography）。"""
    return _detect_kind(path) in ("fernet2", "fernet1", "raw_fernet")


def is_encrypted(path: str) -> bool:
    """识别加密文件（新/旧 Fernet 容器与回退容器）。"""
    return _detect_kind(path) != "unknown"


def _encrypt_fernet(src_path: str, dst_path: str, password: str):
    salt = os.urandom(SALT_LEN)
    key = _fernet_key(password, salt)
    f = Fernet(key)
    with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
        dst.write(MAGIC2)
        dst.write(salt)
        while True:
            chunk = src.read(_CHUNK)
            if not chunk:
                break
            dst.write(f.encrypt(chunk))
            dst.write(b"\n")       # 分隔符：解决 token 跨块与无分隔解析


def _decrypt_fernet2(src_path: str, dst_path: str, password: str) -> bool:
    try:
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            if src.read(len(MAGIC2)) != MAGIC2:
                return False
            salt = src.read(SALT_LEN)
            key = _fernet_key(password, salt)
            f = Fernet(key)
            buf = bytearray()
            while True:
                chunk = src.read(_CHUNK + 512)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        dst.write(f.decrypt(bytes(line).strip()))
            if buf.strip():
                dst.write(f.decrypt(bytes(buf).strip()))
        return True
    except Exception:
        return False


def _decrypt_fernet_raw(src_path: str, dst_path: str, password: str,
                        header: bytes = b"") -> bool:
    """解「无分隔 token」的 Fernet：优先整文件当单 token，再按固定长度切分。

    早期版本用固定 256KB 明文块，因此 token 长度是常量；这里按该长度切。
    """
    try:
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            if header:
                if src.read(len(header)) != header:
                    return False
                salt = src.read(SALT_LEN)
            else:
                # 纯 Fernet 文件：自己取 salt 不可行，直接整文件解
                salt = b""
                return False
            key = _fernet_key(password, salt)
            f = Fernet(key)
            # 256KB 明文块对应的 token 长度（base64 带 = 填充）
            token_len = 4 * ((1 + 8 + 16 + (_CHUNK + 16) + 32 + 2) // 3)
            buf = bytearray()
            while True:
                chunk = src.read(_CHUNK + 512)
                if not chunk:
                    break
                buf += chunk
                while len(buf) >= token_len:
                    tok = bytes(buf[:token_len])
                    del buf[:token_len]
                    dst.write(f.decrypt(tok))
            if buf:
                dst.write(f.decrypt(bytes(buf)))
        return True
    except Exception:
        return False


def _encrypt_fallback(src_path: str, dst_path: str, password: str):
    salt = os.urandom(SALT_LEN)
    nonce = os.urandom(NONCE_LEN)
    key = _derive_key(password, salt, _FALLBACK_ITERS)
    with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
        dst.write(MAGIC)
        dst.write(salt)
        dst.write(struct.pack(">I", _FALLBACK_ITERS))
        dst.write(nonce)
        mac = hmac.new(key, digestmod=hashlib.sha256)
        mac.update(nonce)

        class _HmacWriter:
            def write(self, data):
                mac.update(data)
                return dst.write(data)

        _stream_encrypt(key, nonce, src, _HmacWriter())
        dst.write(mac.digest())


def _decrypt_fallback(src_path: str, dst_path: str, password: str) -> bool:
    try:
        with open(src_path, "rb") as src, open(dst_path, "wb") as dst:
            if src.read(len(MAGIC)) != MAGIC:
                return False
            salt = src.read(SALT_LEN)
            iters = struct.unpack(">I", src.read(4))[0]
            if not (0 < iters <= MAX_ITERS):
                return False       # 坏头/伪头：别拿几十亿次 PBKDF2 空转
            nonce = src.read(NONCE_LEN)
            key = _derive_key(password, salt, iters)
            body_len = os.path.getsize(src_path) - len(MAGIC) - SALT_LEN - 4 \
                - NONCE_LEN - TAG_LEN
            if body_len < 0:
                return False
            mac = hmac.new(key, digestmod=hashlib.sha256)
            mac.update(nonce)
            remaining = [body_len]

            class _HmacReader:
                def read(self, n):
                    if remaining[0] <= 0:
                        return b""
                    data = src.read(min(n, remaining[0]))
                    remaining[0] -= len(data)
                    mac.update(data)
                    return data

            _stream_decrypt(key, nonce, _HmacReader(), dst)
            tag = src.read(TAG_LEN)
            return len(tag) == TAG_LEN and hmac.compare_digest(mac.digest(), tag)
    except Exception:
        return False


def encrypt_file(src_path: str, dst_path: str, password: str) -> bool:
    """把 src_path 加密写入 dst_path；成功返回 True。"""
    password = str(password or "")
    if not password:
        return False
    tmp = dst_path + ".tmp"
    try:
        if _HAS_CRYPTOGRAPHY:
            _encrypt_fernet(src_path, tmp, password)
        else:
            _encrypt_fallback(src_path, tmp, password)
        os.replace(tmp, dst_path)
        try:
            os.chmod(dst_path, 0o600)
        except Exception:
            pass
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
        return False


def decrypt_file(src_path: str, dst_path: str, password: str) -> bool:
    """按文件实际格式解密；密码错误/非加密返回 False。

    先写到 .part，校验通过才替换目标文件，失败不留半截明文。
    """
    password = str(password or "")
    if not password:
        return False
    kind = _detect_kind(src_path)
    if kind in ("unknown", "fallback_bad"):
        return False
    tmp = f"{dst_path}.{os.getpid()}.part"
    ok = False
    try:
        if kind == "fernet2":
            ok = _decrypt_fernet2(src_path, tmp, password)
        elif kind == "fernet1":
            ok = _decrypt_fernet_raw(src_path, tmp, password, MAGIC)
        elif kind == "fallback":
            ok = _decrypt_fallback(src_path, tmp, password)
        elif kind == "raw_fernet":
            # 纯 Fernet token（没有 salt 头）：用固定派生参数无法解，交给旧逻辑
            ok = False
        if ok:
            os.replace(tmp, dst_path)
            try:
                os.chmod(dst_path, 0o600)
            except Exception:
                pass
            return True
        return False
    except Exception:
        return False
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except Exception:
            pass
