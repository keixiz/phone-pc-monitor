"""局域网 UDP 自动发现：HMAC 持有性证明、应答端与主动搜索（纯标准库 + asyncio）。

安全约束：UDP 报文绝不包含 token 明文；proof = HMAC-SHA256(token, nonce + ':' + port) 前 32 位 hex。
"""
from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import socket
import sys
from hashlib import sha256

_APP = "phone-pc-monitor"
_MAX_PACKET = 4096


def _make_proof(token: str, nonce: str, port: int) -> str:
    msg = (nonce + ":" + str(port)).encode("utf-8")
    return hmac.new(str(token).encode("utf-8"), msg, sha256).hexdigest()[:32]


def _json_bytes(obj: dict) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def make_probe(nonce: str | None = None) -> bytes:
    """构造 discover 探测包；不传 nonce 时生成 16 字节随机 hex（32 字符）。"""
    if nonce is None:
        nonce = secrets.token_hex(16)
    return _json_bytes({"app": _APP, "type": "discover", "nonce": nonce})


def make_announce(token: str, port: int, nonce: str, name: str = "", version: str = "") -> bytes:
    """构造 announce 应答包（不含 token 明文，proof 绑定 nonce 与 HTTP 端口）。"""
    port_int = int(port)
    payload = {
        "app": _APP,
        "type": "announce",
        "name": name if name else socket.gethostname(),
        "os": sys.platform,
        "port": port_int,
        "version": version if version else "",
        "nonce": nonce,
        "proof": _make_proof(token, nonce, port_int),
    }
    return _json_bytes(payload)


def verify_announce(pkt: bytes, token: str) -> dict | None:
    """校验应答包与 HMAC proof，成功返回不含 token/proof 的 5 键字典，任何异常返回 None。"""
    try:
        if not isinstance(pkt, (bytes, bytearray)) or not (0 < len(pkt) <= _MAX_PACKET):
            return None
        if not isinstance(token, str):
            return None
        data = json.loads(bytes(pkt).decode("utf-8"))
        if not isinstance(data, dict):
            return None
        if data.get("app") != _APP or data.get("type") != "announce":
            return None

        nonce = data.get("nonce")
        if not isinstance(nonce, str) or not (1 <= len(nonce) <= 64):
            return None

        port = data.get("port")
        if isinstance(port, bool) or not isinstance(port, int) or not (1 <= port <= 65535):
            return None

        proof = data.get("proof")
        if not isinstance(proof, str) or len(proof) != 32:
            return None

        expected = _make_proof(token, nonce, port)
        if not hmac.compare_digest(expected, proof):
            return None

        def _s(key: str) -> str:
            v = data.get(key, "")
            return v if isinstance(v, str) else ""

        return {
            "name": _s("name"),
            "os": _s("os"),
            "port": port,
            "version": _s("version"),
            "nonce": nonce,
        }
    except Exception:
        return None


class DiscoveryResponder:
    """被控端 UDP 应答器：绑定 0.0.0.0:bind_port，回应持有同一 token 的合法探测。"""

    def __init__(self, token_getter, port_getter, bind_port: int = 45678, version: str = ""):
        self.token_getter = token_getter
        self.port_getter = port_getter
        self.bind_port = int(bind_port)
        self.version = version
        self.bound_port: int | None = None
        self._sock: socket.socket | None = None
        self._task: asyncio.Task | None = None

    async def start(self):
        if self._task is not None and not self._task.done():
            return
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            sock.bind(("0.0.0.0", self.bind_port))
            sock.setblocking(False)
            self._sock = sock
            self.bound_port = sock.getsockname()[1]
            self._task = asyncio.create_task(self._serve_loop(), name="lan-discovery-responder")
        except Exception:
            sock.close()
            self._sock = None
            raise

    async def _serve_loop(self):
        sock = self._sock
        loop = asyncio.get_running_loop()
        try:
            while sock is not None:
                try:
                    data, addr = await loop.sock_recvfrom(sock, 65535)
                except asyncio.CancelledError:
                    raise
                except OSError:
                    break
                if not data or len(data) > _MAX_PACKET:
                    continue
                try:
                    msg = json.loads(data.decode("utf-8"))
                    if not isinstance(msg, dict):
                        continue
                    if msg.get("app") != _APP or msg.get("type") != "discover":
                        continue
                    nonce = msg.get("nonce")
                    if not isinstance(nonce, str) or not (1 <= len(nonce) <= 64):
                        continue
                    token = self.token_getter()
                    if not token:  # 空 token 不应答任何包
                        continue
                    port = int(self.port_getter())
                    reply = make_announce(
                        str(token), port, nonce,
                        name=socket.gethostname(), version=self.version,
                    )
                    if len(reply) <= _MAX_PACKET:
                        await loop.sock_sendto(sock, reply, addr)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    continue
        except asyncio.CancelledError:
            pass

    async def stop(self):
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
        elif task is not None:
            try:
                task.exception()
            except Exception:
                pass
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass


async def discover_lan(
    port: int = 45678,
    timeout: float = 1.5,
    token: str = "",
    target_addrs: list | None = None,
) -> list:
    """发送探测并在 timeout 秒内收集 HMAC 校验通过的局域网设备列表（异常安全）。"""
    results: list = []
    seen: set = set()
    sock: socket.socket | None = None
    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.bind(("0.0.0.0", 0))
        sock.setblocking(False)
        loop = asyncio.get_running_loop()

        addrs = list(target_addrs) if target_addrs is not None else ["255.255.255.255", "127.255.255.255"]
        probe = make_probe()
        for target in addrs:
            try:
                dest = target if isinstance(target, tuple) else (target, int(port))
                await loop.sock_sendto(sock, probe, dest)
            except Exception:
                continue

        deadline = loop.time() + max(0.0, float(timeout))
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            try:
                data, addr = await asyncio.wait_for(loop.sock_recvfrom(sock, 65535), timeout=remaining)
            except (asyncio.TimeoutError, TimeoutError):
                break
            except OSError:
                break
            except Exception:
                continue
            if len(data) > _MAX_PACKET:
                continue
            info = verify_announce(data, token)
            if info is None:
                continue
            ip = addr[0] if addr else ""
            key = (info["name"], ip, info["port"])
            if key in seen:
                continue
            seen.add(key)
            results.append({
                "name": info["name"],
                "os": info["os"],
                "port": info["port"],
                "version": info["version"],
                "ip": ip,
            })
    except Exception:
        pass
    finally:
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
    return results
