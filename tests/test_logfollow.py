import pytest
import desktop.logfollow as mod

CASES = [
    ("lgf_follow_intent", (1,)),
    ("lgf_frame_merge", (1,)),
    ("lgf_state_keep", (1,)),
    ("lgf_pixel_offset", (1,)),
    ("lgf_filter_anchor", (1,)),
    ("lgf_incremental_append", (1,)),
    ("load_logfollow", (1,)),
    ("build_logfollow", (1,)),
    ("render_logfollow", (1,)),
    ("validate_logfollow", (1,)),
    ("metrics_logfollow", (1,)),
    ("audit_logfollow", (1,)),
    ("fallback_logfollow", (1,)),
    ("determinism_logfollow", (1,)),
    ("replay_logfollow", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
