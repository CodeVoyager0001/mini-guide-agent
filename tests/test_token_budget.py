from app.token_budget import estimate_tokens, fit_context


def test_estimate_tokens():
    assert estimate_tokens("") == 0
    assert estimate_tokens("你好世界") == 4          # CJK 一字一 token
    assert estimate_tokens("hello world") == 3      # ceil(11/4)
    assert estimate_tokens("你好 hello") == 2 + 2   # 2 CJK + ceil(6/4)


def test_fit_no_trim_when_within_budget():
    history = [{"role": "user", "content": "你好"}]
    evidence = [{"score": 0.9, "text": "短片段"}]
    result = fit_context(system="系统", history=history, evidence=evidence, max_tokens=4000)
    assert result.dropped_history == 0
    assert result.dropped_evidence == 0
    assert len(result.history) == 1 and len(result.evidence) == 1


def test_history_trims_oldest_first():
    history = [{"role": "user", "content": f"第{i}条" + "内容" * 120} for i in range(8)]
    result = fit_context(system="系统", history=history, evidence=[], max_tokens=1200, output_reserve=200)
    assert result.dropped_history > 0
    assert len(result.history) < len(history)
    # 保留的必须是较新的（原列表尾部）
    assert result.history[-1]["content"] == history[-1]["content"]


def test_evidence_trims_lowest_score_first():
    evidence = [
        {"score": 0.9, "text": "高" + "内容" * 200},
        {"score": 0.1, "text": "低" + "内容" * 200},
        {"score": 0.5, "text": "中" + "内容" * 200},
    ]
    result = fit_context(system="系统", history=[], evidence=evidence, max_tokens=1200, output_reserve=200)
    assert result.dropped_evidence >= 1
    kept_scores = [item["score"] for item in result.evidence]
    assert 0.9 in kept_scores
    assert 0.1 not in kept_scores


def test_system_over_budget_reports_flag():
    result = fit_context(system="长" * 5000, history=[{"role": "user", "content": "x"}],
                         evidence=[], max_tokens=1000, output_reserve=200)
    assert result.system_over_budget is True
    assert result.history == []
