"""logfollow 六项修复的行为测试（在自带契约测试之外追加）。

运行：python3 -m pytest -q
这些测试把题目描述的六个缺陷模式逐条变成可执行不变量，
所有几何数字都来自模块自身的确定性布局模型。
"""

import json

import pytest

import desktop.logfollow as m

ENTRIES = [
    "lgf_follow_intent", "lgf_frame_merge", "lgf_state_keep",
    "lgf_pixel_offset", "lgf_filter_anchor", "lgf_incremental_append",
    "load_logfollow", "build_logfollow", "render_logfollow",
    "validate_logfollow", "metrics_logfollow", "audit_logfollow",
    "fallback_logfollow", "determinism_logfollow", "replay_logfollow",
]


# ---------------------------------------------------------------------------
# 0. 契约入口
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name", ENTRIES)
def test_entry_returns_json_safe_envelope(name):
    r = getattr(m, name)(1)
    assert isinstance(r, dict)
    assert r["ok"] is True, r.get("error")
    assert isinstance(r["policy"], str) and r["policy"]
    # 所有 (1) 演示结果都必须能 JSON 序列化（平台探针可能 json 打印）。
    json.dumps(r, ensure_ascii=False)


def test_shipped_contract_names_present():
    for name in ENTRIES:
        assert callable(getattr(m, name))


# ---------------------------------------------------------------------------
# 1. 跟随按用户意图
# ---------------------------------------------------------------------------

def test_follow_intent_demo_verified():
    r = m.lgf_follow_intent(1)
    assert r["verified"] is True
    assert r["fix"] == "follow-by-user-intent"


def test_follow_intent_user_scroll_up_disarms_and_appends_do_not_yank():
    r = m.lgf_follow_intent(1)
    fx = r["fixed"]
    assert fx["follow_after_scroll_up"] is False
    assert fx["view_position_preserved"] is True
    assert fx["yanked_to_bottom"] is False
    assert fx["scroll_top_after_append_px"] == pytest.approx(r["user_scroll"]["target_top_px"])
    # 读取历史期间的追加帧一次滚动写入都不应产生。
    assert fx["scroll_writes_during_history_read"] == 0
    # 回到底部后重新武装。
    assert fx["follow_rearmed_on_return_to_bottom"] is True
    assert r["after_follow_append"]["at_bottom"] is True


def test_follow_intent_legacy_behavior_yanks():
    r = m.lgf_follow_intent(1)
    leg = r["legacy"]
    assert leg["yanked_to_bottom"] is True
    assert leg["context_lost"] is True
    assert leg["scroll_after_append_px"] == leg["max_scroll_px"]
    assert leg["scroll_writes_per_append"] == 8


def test_panel_intent_state_machine_directly():
    panel = m.LogFollowPanel(m.DEFAULT_CONFIG, "t", entries=m.demo_log_entries())
    assert panel.follow is True and panel.at_bottom()
    read_y = panel.layout.line_top[12]
    ev = panel.apply_user_scroll(read_y)
    assert ev["intent"] == "follow-disarmed-by-user" and panel.follow is False
    panel.ingest(m.generate_entries(10, start=48))
    rep = panel.flush_frame(frame=1)
    assert rep["scroll_writes_this_frame"] == 0
    assert panel.scroll_top == pytest.approx(read_y)  # 像素位置原样保留
    panel.resume_follow()
    assert panel.follow is True and panel.at_bottom()
    panel.ingest(m.generate_entries(3, start=58))
    rep2 = panel.flush_frame(frame=2)
    assert rep2["scroll_writes_this_frame"] == 1
    assert panel.at_bottom()


# ---------------------------------------------------------------------------
# 2. 滚动按帧合并
# ---------------------------------------------------------------------------

def test_frame_merge_demo_verified():
    r = m.lgf_frame_merge(1)
    assert r["verified"] is True


def test_frame_merge_600_requests_in_12_frames_becomes_12_writes():
    r = m.lgf_frame_merge(1)
    mg = r["merge"]
    assert mg["raw_scroll_requests"] == 600
    assert mg["merged_scroll_writes"] == 12
    assert mg["coalesced_requests"] == 588
    assert mg["max_writes_per_frame"] == 1
    assert all(t["writes_in_frame"] == 1 for t in r["frame_traces"])
    assert r["jitter"]["legacy_scroll_writes"] == 600
    assert r["jitter"]["fixed_scroll_writes"] == 12
    assert r["jitter"]["reduction_ratio"] == pytest.approx(0.98, abs=1e-6)


def test_frame_merge_mega_burst_single_frame():
    r = m.lgf_frame_merge(1)
    assert r["mega_burst"]["requests"] == 500
    assert r["mega_burst"]["writes"] == 1
    assert r["mega_burst"]["coalesced"] == 500


def test_frame_batcher_coalesces_last_target():
    b = m.FrameBatcher()
    for t in (10.0, 20.0, 30.0):
        b.request(t, frame=0)
    records = b.flush_frame(0)
    assert len(records) == 1 and records[0]["target_px"] == 30.0
    assert records[0]["requests_coalesced"] == 3
    assert b.requests == 3 and b.flushes == 1


# ---------------------------------------------------------------------------
# 3. 状态按面板保留
# ---------------------------------------------------------------------------

def test_state_keep_demo_verified():
    r = m.lgf_state_keep(1)
    assert r["verified"] is True


def test_state_keep_pixel_exact_restore_across_tab_switch():
    r = m.lgf_state_keep(1)
    main = r["main"]
    assert main["pixel_exact_restore"] is True
    assert main["follow_state_restored"] is True
    assert main["top_visible_line_restored"] is True
    ret = main["after_return"]
    assert ret["follow"] is False
    assert ret["scroll_top_px"] == pytest.approx(main["read_position_px"])
    assert ret["top_visible_id"] == main["read_line_id"]
    # 另一个面板的状态独立。
    assert r["deploy"]["state_independent"] is True
    assert r["switch_log"] == [
        {"from": "logs-main", "to": "logs-deploy"},
        {"from": "logs-deploy", "to": "logs-main"},
    ]


def test_state_keep_legacy_remount_jumps_to_end():
    r = m.lgf_state_keep(1)
    leg = r["legacy"]
    assert leg["state_reset"] is True and leg["jump_to_end"] is True
    assert leg["returned_follow"] is True
    assert leg["returned_scroll_top_px"] == leg["max_scroll_px"]
    assert leg["returned_bottom_visible_id"] == "L0048"


def test_panel_state_store_keeps_instance_identity():
    store = m.PanelStateStore(m.DEFAULT_CONFIG)
    a = store.register("a", m.demo_log_entries())
    b = store.register("b", m.generate_entries(5, prefix="D"))
    a.apply_user_scroll(a.layout.line_top[10])
    a.pause_follow()
    store.switch_to("b")
    b.pause_follow()
    store.switch_to("a")
    assert store.get("a") is a
    snap = a.snapshot()
    assert snap["follow"] is False
    assert snap["scroll_top_px"] == pytest.approx(a.layout.line_top[10])
    assert store.active_id == "a"


# ---------------------------------------------------------------------------
# 4. 定位按像素偏移
# ---------------------------------------------------------------------------

def test_pixel_offset_demo_verified():
    r = m.lgf_pixel_offset(1)
    assert r["verified"] is True


def test_pixel_offset_corpus_numbers():
    r = m.lgf_pixel_offset(1)
    t = r["target"]
    # 目标 L0022（下标 21）：前面的超长行把像素顶距从 441 推到 840。
    assert t["id"] == "L0022"
    assert t["naive_line_index_formula_px"] == 441.0
    assert t["pixel_top_px"] == 840.0
    assert t["offset_error_px"] == 399.0
    al = r["alignment"]
    assert al["pixel_aligned"] is True and al["pixel_method_landed_index"] == 21
    assert al["naive_misaligned"] is True and al["naive_method_landed_index"] < 21


def test_pixel_offset_wrapping_example_accounts_height():
    r = m.lgf_pixel_offset(1)
    w = r["wrapping_example"]
    assert w["line_id"] == "L0005"
    assert w["visual_rows"] > 1
    assert w["wrap_height_accounted"] is True
    assert w["next_line_top_px"] == pytest.approx(
        r["line_offsets_px"][w["index"] + 1]["top_px"])


def test_layout_line_at_pixel_uses_real_offsets():
    entries = [{"id": "a", "text": "短"},
               {"id": "b", "text": "这是一条" + "很长的中文日志内容" * 6},
               {"id": "c", "text": "尾行"}]
    lay = m.build_layout(entries, m.DEFAULT_CONFIG)
    assert lay.rows_per_line[1] > 1
    # 第一行高 21；第二行顶距 21，且其块高度 = rows*21。
    assert lay.line_top[1] == 21.0
    assert lay.line_top[2] == 21.0 + lay.line_height_px[1]
    assert lay.line_at_pixel(lay.line_top[2]) == 2
    assert lay.line_at_pixel(lay.line_top[1] + 1) == 1


def test_wrap_cjk_width_and_break():
    assert m.char_width("中") == 2 and m.char_width("A") == 1
    assert m.text_width("中文A") == 5
    rows = m.wrap_log_line("中" * 100, 32)  # 每行 16 个中文字
    assert all(m.text_width(r) <= 34 for r in rows)  # 允许避头尾余量
    assert len(rows) >= 6


# ---------------------------------------------------------------------------
# 5. 过滤按位置锚点
# ---------------------------------------------------------------------------

def test_filter_anchor_demo_verified():
    r = m.lgf_filter_anchor(1)
    assert r["verified"] is True


def test_filter_anchor_primary_preserves_id_and_phase():
    r = m.lgf_filter_anchor(1)
    fr = r["filter_result"]
    assert fr["before_count"] == 48 and fr["after_count"] == 6
    assert fr["matched_ids"] == ["L0006", "L0014", "L0022", "L0030", "L0038", "L0046"]
    rs = fr["restore"]
    assert rs["anchor_survives"] is True and rs["fallback"] is False
    assert rs["new_index"] == 2 and rs["landed_id"] == "L0022"
    assert fr["phase_restored"] is True and fr["context_preserved"] is True
    # 新列表中 L0022 顶距 42px，加 7px 相位 -> 滚动 49px。
    assert rs["new_line_top_px"] == 42.0
    assert rs["new_scroll_top_px"] == pytest.approx(49.0)


def test_filter_anchor_missing_line_falls_back_to_nearest_survivor():
    r = m.lgf_filter_anchor(1)
    fb = r["anchor_missing_case"]
    assert fb["missing_anchor_id"] == "L0011"
    assert fb["nearest_fallback_correct"] is True
    rep = fb["fallback_report"]
    assert rep["fallback"] is True
    assert rep["new_anchor_id"] == "L0014"  # 距下标 10 最近的 ERROR 下标 13


def test_filter_anchor_legacy_resets_to_top():
    r = m.lgf_filter_anchor(1)
    leg = r["legacy"]
    assert leg["context_lost"] is True
    assert leg["scroll_after_filter_px"] == 0.0
    assert leg["top_visible_id"] == "L0006"


def test_filter_anchor_engine_roundtrip_clear():
    # 矮视口：过滤后的 6 行 ERROR 结果仍可滚动，像素锚点还原才有意义。
    small_cfg = {"viewport_height": 120.0}
    store_panel = m.LogFollowPanel(small_cfg, "p", entries=m.demo_log_entries())
    assert store_panel.max_scroll() > store_panel.layout.line_top[21] + 7
    store_panel.restore_scroll(store_panel.layout.line_top[21] + 7)
    anchor = m.capture_anchor(store_panel)
    rep = store_panel.apply_filter("ERROR", anchor=anchor)
    assert rep["restore"]["context_preserved"] is True
    # 清空过滤：以当前锚点再还原回全量布局的同一像素位置。
    rep2 = store_panel.apply_filter("")
    assert rep2["restore"]["context_preserved"] is True
    assert store_panel.keyword == ""


# ---------------------------------------------------------------------------
# 6. 追加按增量插入
# ---------------------------------------------------------------------------

def test_incremental_append_demo_verified():
    r = m.lgf_incremental_append(1)
    assert r["verified"] is True


def test_incremental_append_measurement_and_reuse_numbers():
    r = m.lgf_incremental_append(1)
    t = r["totals"]
    assert t["final_line_count"] == 75  # 20 + 5*10 + 最后 5 行暂停追加
    assert t["incremental_layout_measurements"] == 70  # 初始 20 + 50 新行
    assert t["legacy_full_rebuild_layout_measurements"] == 270
    assert t["legacy_full_rebuilds"] == 5
    assert t["existing_entry_objects_identity_preserved"] is True
    assert t["ids_order_stable"] is True
    assert t["layout_height_consistent"] is True
    assert t["scroll_unchanged_while_follow_paused"] is True
    assert all(b["full_rebuild"] is False and b["inserted_count"] == 10
               for b in r["batches"])


def test_layout_append_only_measures_new_lines():
    lay = m.build_layout(m.generate_entries(5, start=0), m.DEFAULT_CONFIG)
    before_total = lay.total_height
    added = lay.append_entries(m.generate_entries(3, start=5))
    assert len(added) == 3
    assert len(lay.entries) == 8 and len(lay.line_top) == 8
    assert lay.line_top[5] == pytest.approx(before_total)
    assert lay.total_height == pytest.approx(before_total + sum(a["height_px"] for a in added))


# ---------------------------------------------------------------------------
# 生命周期函数
# ---------------------------------------------------------------------------

def test_load_logfollow_default_and_custom():
    r = m.load_logfollow(1)
    assert r["loaded"] is True and r["line_count"] == 48
    assert r["corpus_ids"][0] == "L0001" and r["corpus_ids"][-1] == "L0048"
    custom = m.load_logfollow({"lines": ["a", "b", "c"], "panel_ids": ["p1"]})
    assert custom["line_count"] == 3 and custom["panel_ids"] == ["p1"]


def test_build_logfollow_pipeline_ok():
    b = m.build_logfollow(1)
    assert b["pipeline_ok"] is True
    assert all(b["summary"]["six_fixes_verified"].values())
    assert b["replay"]["all_checks_passed"] is True
    assert b["initial_view"]["follow"] is True
    assert b["initial_view"]["bottom_visible_id"] == "L0048"


def test_render_logfollow_html_text_and_viewmodel():
    r = m.render_logfollow(1)
    assert r["rendered"] is True
    assert 'data-line-id="L0001"' in r["html"]
    assert 'data-line-id="L0022"' in r["html"]
    assert r["contains_pixel_anchors"] is True
    assert "L0022" in r["text"] and "840.0px" in r["text"]
    assert r["view_model"]["follow"] is True
    # 过滤渲染：HTML 只含命中行。
    rf = m.render_logfollow({"keyword": "ERROR"})
    assert 'data-line-id="L0022"' in rf["html"]
    assert 'data-line-id="L0001"' not in rf["html"]


def test_validate_logfollow_default_and_bad_config():
    v = m.validate_logfollow(1)
    assert v["valid"] is True
    assert v["valid_config"] is True
    assert v["bad_config_rejected"] is True
    assert v["checks_passed"] == v["checks_total"] == 11
    bad = m.validate_logfollow({"config": {"viewport_height": 0, "content_width": -1}})
    assert bad["valid"] is False and bad["valid_config"] is False
    assert any("viewport_height" in i for i in bad["issues"])
    garbage = m.validate_logfollow({"config": {"font_size": "nope"}})
    assert garbage["valid"] is False


def test_metrics_all_requirements_met():
    mt = m.metrics_logfollow(1)
    assert mt["all_requirements_met"] is True
    assert all(mt["checks"].values())
    assert mt["merged_scroll_writes"] == 12
    assert mt["raw_scroll_requests"] == 600
    assert mt["filter_anchors_preserved"] == 2
    assert mt["yank_events_fixed"] == 0


def test_audit_passes_all_six_and_stages():
    au = m.audit_logfollow(1)
    assert au["passed"] is True
    assert au["all_stages_ran"] is True
    assert au["violations"] == []
    assert len(au["checks"]) == 6
    assert all(c["passed"] for c in au["checks"])
    assert len(au["events"]) >= 10


def test_fallback_safe_and_garbage_resilient():
    fb = m.fallback_logfollow(1)
    assert fb["all_safe"] is True and fb["all_errors_structured"] is True
    assert fb["structured_errors"] == []
    assert fb["garbage_input_safe"] is True
    assert all(v == "ok" or v == "throttled" for v in fb["stage_status"].values())
    assert "overflow-anchor" in fb["css"]


def test_determinism_identical_hashes():
    d = m.determinism_logfollow(1)
    assert d["deterministic"] is True and d["identical"] is True and d["runs"] == 3
    assert len(set(d["hashes"])) == 1
    # 独立再算一次，哈希稳定。
    assert m.determinism_logfollow(1)["hash"] == d["hash"]


def test_replay_default_timeline():
    rp = m.replay_logfollow(1)
    assert rp["ok"] is True and rp["replayed"] == 16
    assert rp["all_checks_passed"] is True
    c = rp["counters"]
    assert c["lines_appended"] == 46
    assert c["tab_switches"] == 2
    assert c["anchor_restorations"] == 2
    assert c["yank_events"] == 0
    assert len(rp["transitions"]) == 16
    # “按行 14 上翻”之后的追加帧不得把视图拉回：滚动像素一致且仍非跟随。
    types = [t["type"] for t in rp["transitions"]]
    scroll_i = types.index("scroll_line")
    read_t = rp["transitions"][scroll_i]
    next_frame = next(t for t in rp["transitions"][scroll_i + 1:] if t["type"] == "frame")
    assert read_t["follow_after"] is False
    assert next_frame["scroll_top_after_px"] == pytest.approx(read_t["scroll_top_after_px"])
    assert next_frame["follow_after"] is False
    # 两次标签切换都发生在 main/deploy 之间。
    assert [t["panel"] for t in rp["transitions"] if t["type"] == "switch_tab"] == [
        "deploy", "main"]


def test_replay_accepts_custom_event_list_without_raising():
    rp = m.replay_logfollow([
        {"type": "append", "panel": "main", "count": 3},
        {"type": "frame", "panel": "main", "frame": 1},
        {"type": "pause", "panel": "main"},
        {"type": "resume", "panel": "main"},
    ])
    assert rp["replayed"] == 4 and rp["ok"] is True


def test_all_entries_tolerate_garbage_arguments():
    # 平台探针可能传任意形状的参数；入口约定是永不向调用方抛栈。
    for name in ENTRIES:
        fn = getattr(m, name)
        r1 = fn(None)
        r2 = fn("乱码输入\n\t")
        r3 = fn({"unexpected": object()})
        assert isinstance(r1, dict) and isinstance(r2, dict) and isinstance(r3, dict)
