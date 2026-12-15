"""Standalone muse.ai gateway client over the Noise tunnel (no browser, no CDP).

Wire protocol (reverse-engineered 2026-12, verified end-to-end):

  * ws url:  wss://hatch.metaaivm.com/v1/noise?vm_id=..&auth_token=..&notary_token=..
             &app_id=hatch-web&app_version=2&request_id=<uuid>
  * handshake: Noise_XX_25519_AESGCM_SHA256 with one muse-specific tweak:
               an extra mixHash(empty) right after InitializeSymmetric.
               msg1 payload = protobuf {field1: 32 random bytes} (client nonce).
  * transport: each websocket binary message is AES-GCM( NoisTransportFrame ) with empty AD,
               nonce = 4 zero bytes + big-endian uint64 counter (starts at 0 after split).
               NoiseTransportFrame { 1: chunk_id, 2: chunk_index, 3: total_chunks, 4: payload }
               chunk payload <= 65489 bytes.
  * plaintext payload:
        ServiceResponse { 1: payload=ServiceFrame }
        ServiceFrame    { 1: stream_id, 3: response=ApplicationResponse, 4: body_chunk=BodyChunk, 5: reset }
        ApplicationResponse { 1: status, 2: headers, 3: body, 4: end_body }
        BodyChunk { 1: data, 2: end_body }
    outbound:
        ServiceRequest  { 2: payload=ServiceFrame }
        ServiceFrame    { 1: stream_id, 2: request=ApplicationRequest }
        ApplicationRequest { 1: verb, 2: path, 3: repeated Header{1:key,2:value}, 4: body, 5: end_body }
  * response bodies are zstd streams (when Accept-Encoding: zstd is sent); a single response
    body arrives split across many BodyChunk frames and must be decompressed incrementally.
"""
from __future__ import annotations

import codecs
import hashlib
import hmac
import json
import os
import struct
import uuid

import zstandard as zstd
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from websockets.sync.client import connect as ws_connect

MAX_CHUNK = 65489
PROTO = b"Noise_XX_25519_AESGCM_SHA256"  # 28 bytes

CAPS = ["hotel_results", "chat_cancel", "delta_stream", "custom_reactions",
        "custom_reactions_facebook_thumbs_up_v1"]


# ---------------------------------------------------------------- protobuf
def varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pb_varint(field: int, n: int) -> bytes:
    return varint((field << 3) | 0) + varint(n)


def pb_bytes(field: int, b: bytes) -> bytes:
    return varint((field << 3) | 2) + varint(len(b)) + b


def parse_pb(b: bytes):
    i, out = 0, []
    n = len(b)
    while i < n:
        tag = 0
        sh = 0
        while True:
            c = b[i]; i += 1
            tag |= (c & 0x7F) << sh; sh += 7
            if not (c & 0x80):
                break
        fn, wt = tag >> 3, tag & 7
        if wt == 0:
            v = 0; sh = 0
            while True:
                c = b[i]; i += 1
                v |= (c & 0x7F) << sh; sh += 7
                if not (c & 0x80):
                    break
            out.append((fn, "v", v))
        elif wt == 2:
            ln = 0; sh = 0
            while True:
                c = b[i]; i += 1
                ln |= (c & 0x7F) << sh; sh += 7
                if not (c & 0x80):
                    break
            out.append((fn, "b", bytes(b[i:i + ln]))); i += ln
        elif wt == 5:
            out.append((fn, "f32", bytes(b[i:i + 4]))); i += 4
        elif wt == 1:
            out.append((fn, "f64", bytes(b[i:i + 8]))); i += 8
        else:
            raise ValueError(f"bad wire type {wt}")
    return out


def get(pb, fn, default=None):
    for f in pb:
        if f[0] == fn:
            return f[2]
    return default


# ---------------------------------------------------------------- Noise XX
class NoiseXX:
    def __init__(self):
        h = bytearray(32)
        h[:len(PROTO)] = PROTO
        self.ck = bytes(h)
        self.h = bytes(h)
        self._mix_hash(b"")  # non-standard: muse does an extra mixHash(empty)
        self.key = None
        self.nonce = 0

    def _mix_hash(self, d: bytes) -> None:
        self.h = hashlib.sha256(self.h + d).digest()

    def _mix_key(self, ikm: bytes) -> None:
        temp = hmac.new(self.ck, ikm, hashlib.sha256).digest()
        o1 = hmac.new(temp, b"\x01", hashlib.sha256).digest()
        o2 = hmac.new(temp, o1 + b"\x02", hashlib.sha256).digest()
        self.ck, self.key, self.nonce = o1, o2, 0

    def _enc(self, ad: bytes, pt: bytes) -> bytes:
        if self.key is None:
            return pt
        nonce = b"\x00" * 4 + struct.pack(">Q", self.nonce); self.nonce += 1
        return AESGCM(self.key).encrypt(nonce, pt, ad)

    def _dec(self, ad: bytes, ct: bytes) -> bytes:
        if self.key is None:
            return ct
        nonce = b"\x00" * 4 + struct.pack(">Q", self.nonce); self.nonce += 1
        return AESGCM(self.key).decrypt(nonce, ct, ad)

    def _enc_hash(self, pt: bytes) -> bytes:
        ct = self._enc(self.h, pt); self._mix_hash(ct); return ct

    def _dec_hash(self, ct: bytes) -> bytes:
        pt = self._dec(self.h, ct); self._mix_hash(ct); return pt

    def write_m1(self) -> bytes:
        self.e = X25519PrivateKey.generate()
        pub = self.e.public_key().public_bytes_raw()
        self._mix_hash(pub)
        payload = b"\x0a\x20" + os.urandom(32)
        return pub + self._enc_hash(payload)

    def read_m2(self, msg: bytes) -> bytes:
        re = msg[:32]; self._mix_hash(re)
        self.re = X25519PublicKey.from_public_bytes(re)
        self._mix_key(self.e.exchange(self.re))
        rs = self._dec_hash(msg[32:80])
        self._mix_key(self.e.exchange(X25519PublicKey.from_public_bytes(rs)))
        return self._dec_hash(msg[80:])

    def write_m3(self) -> bytes:
        e2 = X25519PrivateKey.generate()
        pub = e2.public_key().public_bytes_raw()
        c1 = self._enc_hash(pub)
        self._mix_key(e2.exchange(self.re))
        c2 = self._enc_hash(b"")
        temp = hmac.new(self.ck, b"", hashlib.sha256).digest()
        o1 = hmac.new(temp, b"\x01", hashlib.sha256).digest()
        o2 = hmac.new(temp, o1 + b"\x02", hashlib.sha256).digest()
        self.send_key, self.recv_key = o1, o2
        return c1 + c2


# ---------------------------------------------------------------- transport
class Transport:
    def __init__(self, xx: NoiseXX):
        self.xx = xx
        self.send_n = 0
        self.recv_n = 0
        self.stream_id = 0
        self.pending: dict[int, dict] = {}

    def _enc(self, pt: bytes) -> bytes:
        nonce = b"\x00" * 4 + struct.pack(">Q", self.send_n); self.send_n += 1
        return AESGCM(self.xx.send_key).encrypt(nonce, pt, b"")

    def _dec(self, ct: bytes) -> bytes:
        nonce = b"\x00" * 4 + struct.pack(">Q", self.recv_n); self.recv_n += 1
        return AESGCM(self.xx.recv_key).decrypt(nonce, ct, b"")

    def encode_service(self, verb: str, path: str, headers: dict | None = None,
                       body: bytes = b"", end_body: bool = True):
        """Returns (stream_id, ServiceRequest plaintext)."""
        ar = pb_bytes(1, verb.encode())
        ar += pb_bytes(2, path.encode())
        for k, v in (headers or {}).items():
            ar += pb_bytes(3, pb_bytes(1, k.encode()) + pb_bytes(2, str(v).encode()))
        if body:
            ar += pb_bytes(4, body)
        ar += pb_varint(5, 1 if end_body else 0)
        self.stream_id += 1
        sid = self.stream_id
        sf = pb_varint(1, sid) + pb_bytes(2, ar)
        return sid, pb_bytes(2, sf)

    def frames_for(self, plaintext: bytes) -> list[bytes]:
        chunks = [plaintext[i:i + MAX_CHUNK] for i in range(0, len(plaintext), MAX_CHUNK)] or [b""]
        cid = int.from_bytes(os.urandom(8), "big") & ((1 << 63) - 1)
        total = len(chunks)
        out = []
        for idx, ch in enumerate(chunks):
            fr = pb_varint(1, cid) + pb_varint(2, idx) + pb_varint(3, total) + pb_bytes(4, ch)
            out.append(self._enc(fr))  # encrypt the WHOLE NoiseTransportFrame
        return out

    def feed(self, raw: bytes) -> list[dict]:
        done = []
        try:
            pt = self._dec(raw)
            fields = parse_pb(pt)
        except Exception:
            return done
        cid = get(fields, 1, 0)
        idx = get(fields, 2, 0)
        total = get(fields, 3, 1)
        chunk = get(fields, 4, b"")
        st = self.pending.setdefault(cid, {"total": total, "parts": {}})
        st["parts"][idx] = chunk
        if len(st["parts"]) == st["total"]:
            blob = b"".join(st["parts"][i] for i in range(st["total"]))
            del self.pending[cid]
            msg = self._parse_service(blob)
            if msg is not None:
                done.append(msg)
        return done

    @staticmethod
    def _parse_service(blob: bytes):
        top = parse_pb(blob)
        payload = get(top, 1)
        if payload is None:
            return None
        sf = parse_pb(payload)
        sid = get(sf, 1, 0)
        for f in sf:
            if f[0] == 3:
                ar = parse_pb(f[2])
                hdrs = {}
                for h in parse_pb(get(ar, 2) or b""):
                    if h[0] == 3:
                        hp = parse_pb(h[2])
                        hdrs[get(hp, 1, b"").decode("utf-8", "replace").lower()] = \
                            get(hp, 2, b"").decode("utf-8", "replace")
                return {"kind": "response", "sid": sid, "status": get(ar, 1, 0), "headers": hdrs,
                        "body": get(ar, 3) or b"", "end_body": get(ar, 4, 0)}
            if f[0] == 4:
                bc = parse_pb(f[2])
                return {"kind": "chunk", "sid": sid, "data": get(bc, 1) or b"", "end_body": get(bc, 2, 0)}
            if f[0] == 5:
                reset = parse_pb(f[2])
                return {"kind": "reset", "sid": sid, "code": get(reset, 1, 0), "reason": get(reset, 2, b"")}
        return None


# ---------------------------------------------------------------- session
class BodyAcc:
    """Incrementally decodes one response body: auto-detects zstd vs raw, keeps bytes + text."""

    def __init__(self):
        self.raw = bytearray()
        self.out = bytearray()
        self.dec = None
        self.mode = None
        self.udec = codecs.getincrementaldecoder("utf-8")("ignore")
        self.text = ""
        self.raw_len = 0
        self.done = False

    def _emit(self, data: bytes):
        if not data:
            return
        self.out += data
        self.text += self.udec.decode(data)

    def feed(self, data: bytes):
        if not data:
            return
        self.raw_len += len(data)
        if self.mode is None:
            self.raw += data
            if len(self.raw) < 4:
                return
            self.mode = "zstd" if bytes(self.raw[:2]) == bytes((40, 181)) else "raw"
            if self.mode == "zstd":
                self.dec = zstd.ZstdDecompressor().decompressobj()
                try:
                    self._emit(self.dec.decompress(bytes(self.raw)))
                except Exception:
                    pass
            else:
                self._emit(bytes(self.raw))
            self.raw.clear()
        elif self.mode == "zstd":
            try:
                self._emit(self.dec.decompress(data))
            except Exception:
                pass
        else:
            self._emit(data)

    def finish(self):
        self.done = True
        if self.mode is None and self.raw:
            self.mode = "raw"
            self._emit(bytes(self.raw))
            self.raw.clear()
        elif self.mode == "zstd" and self.dec is not None:
            try:
                self._emit(self.dec.flush())
            except Exception:
                pass


class GatewaySession:
    """One connected noise session: handshake + multiplexed HTTP-over-tunnel requests."""

    def __init__(self, ws_url: str, *, timeout: float = 20.0):
        from fingerprint import random_browser_headers
        self.conn = ws_connect(ws_url, max_size=None, ping_interval=None, open_timeout=timeout,
                               origin="https://muse.ai",
                               user_agent_header=random_browser_headers()["User-Agent"])
        self.xx = NoiseXX()
        self.conn.send(self.xx.write_m1())
        m2 = self.conn.recv(timeout=timeout)
        self.xx.read_m2(m2)
        self.conn.send(self.xx.write_m3())
        self.tr = Transport(self.xx)
        self.responses: dict[int, dict] = {}
        self.bodies: dict[int, BodyAcc] = {}
        self.resets: dict[int, dict] = {}

    def request(self, verb: str, path: str, body_obj=None, headers: dict | None = None) -> int:
        hdrs = {"Content-Type": "application/json", "x-app-id": "hatch-web",
                "Accept-Language": "zh-CN", "Accept-Encoding": "zstd",
                "x-request-id": str(uuid.uuid4())}
        if headers:
            hdrs.update(headers)
        body = json.dumps(body_obj, ensure_ascii=False).encode() if body_obj is not None else b""
        sid, plain = self.tr.encode_service(verb, path, hdrs, body, True)
        for fr in self.tr.frames_for(plain):
            self.conn.send(fr)
        return sid

    def poll(self, timeout: float = 1.0) -> None:
        try:
            raw = self.conn.recv(timeout=timeout)
        except TimeoutError:
            return
        if isinstance(raw, str):
            raw = raw.encode()
        for m in self.tr.feed(raw):
            k = m.get("kind")
            sid = m.get("sid")
            if k == "response":
                self.responses[sid] = {"status": m["status"], "headers": m["headers"],
                                       "end": m["end_body"]}
                if m.get("body"):
                    self._body(sid).feed(m["body"])
                if m.get("end_body") and sid in self.bodies:
                    self.bodies[sid].finish()
            elif k == "chunk":
                acc = self._body(sid)
                acc.feed(m["data"])
                if m.get("end_body"):
                    acc.finish()
            elif k == "reset":
                self.resets[sid] = m

    def _body(self, sid: int) -> BodyAcc:
        acc = self.bodies.get(sid)
        if acc is None:
            acc = BodyAcc()
            self.bodies[sid] = acc
        return acc

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass
