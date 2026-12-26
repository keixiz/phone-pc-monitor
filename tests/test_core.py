"""核心逻辑单测：版本比较、路径安全、推流档位、同步清单缓存。

这些函数是"错了不会报错、只会在真机上表现成怪现象"的那一类
（比如 4.11 < 4.9 的字符串比较、切档位越切越糊、同步清单越刷越慢），
所以优先给它们上测试。
"""
import os


# ---------- 版本号 ----------

def test_parse_version_strips_v_and_suffix(mon):
    assert mon._parse_version("v4.11") == ((4, 11), False)
    assert mon._parse_version("4.9") == ((4, 9), False)
    assert mon._parse_version("  V4.10.2 ") == ((4, 10, 2), False)
    assert mon._parse_version("4.12-beta1") == ((4, 12), False)
    assert mon._parse_version("dev-abc123") == ((), True)
    assert mon._parse_version("") is None
    assert mon._parse_version("abc") is None


def test_compare_versions_is_numeric_not_lexical(mon):
    # 字符串比较会得出 "4.9" > "4.11"，这是最容易踩的坑
    assert mon._compare_versions("4.11", "4.9") > 0
    assert mon._compare_versions("4.9", "4.11") < 0
    assert mon._compare_versions("v4.11", "4.11") == 0


def test_version_relation(mon):
    assert mon._version_relation("v4.12", "4.11") == "newer"
    assert mon._version_relation("4.11", "4.11") == "same"
    assert mon._version_relation("4.10", "4.11") == "older"
    assert mon._version_relation("dev-abc", "4.11") == "dev"


# ---------- 路径安全 ----------

def test_safe_member_blocks_escape(mon):
    assert mon._safe_member("static/index.html") == "static/index.html"
    assert mon._safe_member("./static/./a.js") == "static/a.js"
    assert mon._safe_member("../evil.py") is None
    assert mon._safe_member("a/../../evil.py") is None
    assert mon._safe_member("/etc/passwd") is None
    assert mon._safe_member("C:/windows/system32/x.dll") is None
    assert mon._safe_member("") is None


def test_safe_rel_path(mon):
    assert mon._safe_rel_path("笔记/2026.txt") == "笔记/2026.txt"
    assert mon._safe_rel_path("/a/b.txt") == "a/b.txt"
    assert mon._safe_rel_path("../x") is None
    assert mon._safe_rel_path("a/../../x") is None
    assert mon._safe_rel_path("..") is None


def test_safe_upload_name(mon):
    assert mon._safe_upload_name("../../etc/passwd") == "passwd"
    assert mon._safe_upload_name("a<b>c?.txt") == "abc.txt"
    # Windows 保留设备名要加前缀，否则写盘会失败
    assert mon._safe_upload_name("CON.txt").startswith("_")
    assert mon._safe_upload_name("") == "upload.bin"


# ---------- 推流档位与自适应 ----------

def test_stream_mode_switch_resets_to_config_baseline(mon):
    """回归：自适应降级不能污染档位基准，否则切一次档位画质就永久变低。"""
    base_quality = mon.STREAM_BASE["quality"]
    state = mon.new_stream_state()
    assert state["base_quality"] == base_quality

    # 切到省流档，再模拟连续高延迟把画质降一级
    assert mon.apply_stream_mode(state, "saver") is True
    assert mon.STREAM["quality"] == mon.STREAM_MODES["saver"]["quality"]
    for _ in range(3):
        mon.apply_stream_feedback(state, 1200)
    assert state["adaptive_level"] == 1
    assert mon.STREAM["quality"] < mon.STREAM_MODES["saver"]["quality"]

    # 切回均衡：基准必须回到 config.json 的值，而不是被降级后的值
    assert mon.apply_stream_mode(state, "balanced") is True
    assert state["base_quality"] == base_quality
    assert mon.STREAM["quality"] == base_quality
    assert state["adaptive_level"] == 0


def test_stream_feedback_low_latency_recovers(mon):
    state = mon.new_stream_state()
    for _ in range(3):
        mon.apply_stream_feedback(state, 900)
    assert state["adaptive_level"] == 1
    for _ in range(10):
        mon.apply_stream_feedback(state, 120)
    assert state["adaptive_level"] == 0
    assert mon.STREAM["quality"] == mon.STREAM_BASE["quality"]


def test_stream_feedback_ignores_bad_input(mon):
    state = mon.new_stream_state()
    mon.apply_stream_feedback(state, None)
    mon.apply_stream_feedback(state, "abc")
    assert state["adaptive_level"] == 0


# ---------- 同步清单的 sha256 缓存 ----------

def test_sync_list_reuses_hash_when_unchanged(mon, tmp_path):
    """文件没变时第二次刷新不能重算 sha256（几 GB 的目录会卡手机好几秒）。"""
    sync_dir = tmp_path / "sync"
    sync_dir.mkdir()
    (sync_dir / "a.txt").write_text("hello", encoding="utf-8")
    (sync_dir / "sub").mkdir()
    (sync_dir / "sub" / "b.txt").write_text("world", encoding="utf-8")

    old_dir = mon.CONFIG.get("sync_dir")
    mon.CONFIG["sync_dir"] = str(sync_dir)
    calls = []
    real = mon._file_sha256
    try:
        mon._file_sha256 = lambda p: (calls.append(p), real(p))[1]
        first = mon._sync_list_files()
        assert len(first) == 2
        assert len(calls) == 2

        calls.clear()
        second = mon._sync_list_files()
        assert calls == [], "文件没变却重算了 sha256"
        assert [x["sha256"] for x in first] == [x["sha256"] for x in second]

        # 改动一个文件：只重算它
        (sync_dir / "a.txt").write_text("hello world", encoding="utf-8")
        calls.clear()
        third = mon._sync_list_files()
        assert calls == [str(sync_dir / "a.txt")]
        assert {x["rel"]: x["sha256"] for x in third} == {
            x["rel"]: x["sha256"] for x in mon._sync_list_files()}

        # 删掉一个文件：缓存里不能残留
        os.remove(str(sync_dir / "sub" / "b.txt"))
        mon._sync_list_files()
        assert all(k.endswith("a.txt") for k in mon._SYNC_HASH_CACHE)
    finally:
        mon._file_sha256 = real
        mon.CONFIG["sync_dir"] = old_dir
        mon._SYNC_HASH_CACHE.clear()


def test_demo_grabber_respects_max_dim(mon):
    """演示模式的合成画面也要按「长边」限制缩放：切省流档时能看出分辨率下降。"""
    import io as _io
    from PIL import Image as _Image

    grab = mon.make_demo_grabber()
    old = dict(mon.STREAM)

    def _size():
        data = grab()
        assert data, "演示抓帧不应返回空"
        return _Image.open(_io.BytesIO(data)).size

    try:
        mon.STREAM["max_dim"] = 1600          # 比 1280×720 大：不缩放
        assert _size() == (1280, 720)
        mon.STREAM["max_dim"] = 960           # 省流档：长边压到 960
        assert _size() == (960, 540)
        mon.STREAM["max_dim"] = 1280          # 流畅档：正好等于长边
        assert _size() == (1280, 720)
    finally:
        mon.STREAM.clear()
        mon.STREAM.update(old)
