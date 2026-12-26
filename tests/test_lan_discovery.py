"""lan_discovery 独立单元测试（含真实回环 UDP asyncio 测试）。"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib.util
import json
import socket
from pathlib import Path


def _load_mod():
    path = Path(__file__).resolve().parent.parent / "lan" / "lan_discovery.py"
    spec = importlib.util.spec_from_file_location("lan_discovery_standalone_test", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


ld = _load_mod()


def _ref_proof(token: str, nonce: str, port: int) -> str:
    msg = f"{nonce}:{port}".encode("utf-8")
    return hmac.new(token.encode("utf-8"), msg, hashlib.sha256).hexdigest()[:32]


def test_make_probe_and_announce_format():
    p1 = ld.make_probe()
    d1 = json.loads(p1.decode("utf-8"))
    assert d1["app"] == "phone-pc-monitor" and d1["type"] == "discover"
    assert isinstance(d1["nonce"], str) and len(d1["nonce"]) == 32
    int(d1["nonce"], 16)

    p2 = ld.make_probe("abc123")
    assert json.loads(p2.decode("utf-8"))["nonce"] == "abc123"

    token = "secret-token"
    pkt = ld.make_announce(token, 8080, "abc123", name="我的电脑", version="1.2.3")
    assert len(pkt) <= 4096
    assert token.encode("utf-8") not in pkt  # 安全铁律：明文 token 绝不出现
    obj = json.loads(pkt.decode("utf-8"))
    assert obj["app"] == "phone-pc-monitor" and obj["type"] == "announce"
    assert obj["port"] == 8080 and obj["nonce"] == "abc123"
    assert obj["name"] == "我的电脑" and obj["version"] == "1.2.3"
    assert obj["proof"] == _ref_proof(token, "abc123", 8080)
    assert obj["os"]


def test_verify_announce_valid_and_no_leak():
    token = "s3cr3t-中文-token"
    pkt = ld.make_announce(token, 18765, "nonce-001", name="PC-A", version="v1")
    info = ld.verify_announce(pkt, token)
    assert info is not None
    assert set(info.keys()) == {"name", "os", "port", "version", "nonce"}
    assert info["port"] == 18765 and info["nonce"] == "nonce-001" and info["name"] == "PC-A"
    assert "token" not in info and "proof" not in info
    assert token not in repr(info)

    # 恰好 4096 字节（合法 JSON 后补空格）允许通过，>4096 拒绝
    padded_4096 = pkt + b" " * (4096 - len(pkt))
    assert ld.verify_announce(padded_4096, token) is not None
    assert ld.verify_announce(pkt + b" " * (4097 - len(pkt)), token) is None


def test_verify_announce_rejects_bad_packets_safely():
    token = "secret-token"
    valid = ld.make_announce(token, 8080, "nonce-good", name="PC")
    assert ld.verify_announce(valid, "wrong-token") is None

    # proof 篡改
    obj = json.loads(valid.decode("utf-8"))
    obj["proof"] = ("0" if obj["proof"][0] != "0" else "f") + obj["proof"][1:]
    assert ld.verify_announce(json.dumps(obj).encode(), token) is None

    # port / nonce 篡改（不重算 proof）均失败
    obj = json.loads(valid.decode("utf-8"))
    obj["port"] = 8081
    assert ld.verify_announce(json.dumps(obj).encode(), token) is None
    obj = json.loads(valid.decode("utf-8"))
    obj["nonce"] = "nonce-other"
    assert ld.verify_announce(json.dumps(obj).encode(), token) is None

    # nonce 空或 >64 字（即使 proof 重算正确也拒绝）
    for bad_nonce in ("", "x" * 65):
        bad = dict(json.loads(valid.decode("utf-8")), nonce=bad_nonce)
        bad["proof"] = _ref_proof(token, bad_nonce, 8080)
        assert ld.verify_announce(json.dumps(bad).encode(), token) is None

    # 非本协议 JSON / 非 JSON / 非法 UTF-8 / 类型错误 / 超大包
    for bad_pkt in (
        b"",
        b"not json",
        b"\xff\xfe\x80",
        b"[]",
        b'{"app":"other","type":"announce"}',
        b'{"app":"phone-pc-monitor","type":"discover"}',
        b'{"app":"phone-pc-monitor","type":"announce","nonce":123,"port":"x"}',
        b"Z" * 4097,
        b"{" + b"A" * 5000,
    ):
        assert ld.verify_announce(bad_pkt, token) is None
    assert ld.verify_announce(None, token) is None  # type: ignore[arg-type]


def test_discovery_responder_and_discover_lan_udp_loopback():
    async def _run():
        state = {"token": "secret-token"}
        responder = ld.DiscoveryResponder(
            token_getter=lambda: state["token"],
            port_getter=lambda: 18765,
            bind_port=0,  # 系统分配临时端口避免冲突
            version="test-1.0",
        )
        await responder.start()
        try:
            assert isinstance(responder.bound_port, int) and responder.bound_port > 0

            # 空 token 不应答任何探测
            state["token"] = ""
            empty_res = await ld.discover_lan(
                port=responder.bound_port, timeout=0.25, token="secret-token", target_addrs=["127.0.0.1"]
            )
            assert empty_res == []
            state["token"] = "secret-token"

            # 先发超大垃圾包与非协议报文，确认应答器不会被打挂
            junk_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                junk_sock.sendto(b"Q" * 5000, ("127.0.0.1", responder.bound_port))
                junk_sock.sendto(b'{"app":"evil","type":"discover","nonce":"n"}', ("127.0.0.1", responder.bound_port))
            finally:
                junk_sock.close()
            await asyncio.sleep(0.05)

            # 正确 token：能搜到模拟设备
            found = await ld.discover_lan(
                port=responder.bound_port, timeout=0.6, token="secret-token", target_addrs=["127.0.0.1"]
            )
            assert len(found) >= 1
            item = found[0]
            assert set(item.keys()) == {"name", "os", "port", "version", "ip"}
            assert item["ip"] == "127.0.0.1" and item["port"] == 18765 and item["version"] == "test-1.0"
            assert "token" not in item and "proof" not in item
            assert "secret-token" not in repr(found)

            # 错误 token：HMAC 校验不通过，得到空列表
            wrong = await ld.discover_lan(
                port=responder.bound_port, timeout=0.4, token="wrong-token", target_addrs=["127.0.0.1"]
            )
            assert wrong == []

            # target_addrs 为空列表时只发空目标集合，不抛错并正常返回列表
            none_res = await ld.discover_lan(
                port=responder.bound_port, timeout=0.05, token="secret-token", target_addrs=[]
            )
            assert none_res == []
        finally:
            await responder.stop()
            await responder.stop()  # 幂等 stop 不报错

    asyncio.run(_run())
