"""Execute the real NEW AGENT JavaScript against isolated catalog fixtures."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess

import pytest

from dashboard import codex_models
from test_gemini_new_agent import _extract_ui_script, _UI_HARNESS

ROOT = Path(__file__).resolve().parents[1]


def run_ui(provider, scenario):
    source = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
    script = ("const CATALOG="+json.dumps({"providers": [provider]})+";\n"
              + _extract_ui_script(source)+"\n"
              + _UI_HARNESS.split("resetSpawnProviderCapabilities();", 1)[0]
              + "resetSpawnProviderCapabilities(); renderSpawnProviders(normalizeSpawnProviders(CATALOG));\n"
              + scenario+"\nprocess.stdout.write(JSON.stringify(out));")
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


@pytest.fixture
def installed_codex(monkeypatch, tmp_path):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path / "stack"))
    monkeypatch.delenv("AGENTSTACK_CODEX_MODELS", raising=False)
    policy = codex_models.LauncherPolicy(binary=str(tmp_path / "bin/codex"), version=(0, 159, 1))
    monkeypatch.setattr(codex_models, "resolve_launcher", lambda: policy)


@pytest.fixture
def provider(installed_codex):
    return codex_models.provider_catalog()


@pytest.mark.parametrize("age", [0, 3600])
def test_free_cache_selects_luna_and_shows_notice_in_new_agent(provider, tmp_path, age):
    (tmp_path / "models_cache.json").write_text(json.dumps({
        "fetched_at": (datetime.now(timezone.utc) - timedelta(seconds=age)).isoformat(),
        "models": [{"slug": "gpt-6-luna"}],
    }))
    provider = codex_models.provider_catalog()
    result = run_ui(provider, """
out.initial=state();out.note=SPM('spm-model-note').textContent;
out.hidden=SPM('spm-model-note').hidden;
selectSpawnModel('gpt-6.1-sol');out.explicit=state();
out.explicitHidden=SPM('spm-model-note').hidden;
""")
    assert result["initial"]["payload"]["model"] == "gpt-6-luna"
    assert "from gpt-6.1-sol to gpt-6-luna" in result["note"]
    assert result["hidden"] is False
    assert result["explicit"]["payload"]["model"] == "gpt-6.1-sol"
    assert result["explicitHidden"] is True


def test_model_switch_removes_unsupported_effort_and_preserves_id(provider):
    result = run_ui(provider, """
selectSpawnModel('gpt-6.1-sol');chooseEffort('ultra');out.sol=state();
selectSpawnModel('gpt-6-luna');out.luna=state();
out.lunaEfforts=displayedEfforts();
""")
    assert result["sol"]["payload"]["model"] == "gpt-6.1-sol"
    assert result["sol"]["payload"]["effort"] == "ultra"
    assert result["luna"]["payload"]["model"] == "gpt-6-luna"
    assert result["luna"]["payload"]["effort"] == "xhigh"
    assert "ultra" not in result["lunaEfforts"]


def test_default_is_not_the_first_cache_candidate(provider):
    provider["models"] = list(reversed(provider["models"]))
    assert provider["models"][0] != codex_models.DEFAULT_MODEL
    result = run_ui(provider, "out.initial=state();")
    assert result["initial"]["payload"]["model"] == codex_models.DEFAULT_MODEL


def test_excluded_default_requires_explicit_selection(provider):
    provider["models"] = ["gpt-6-luna", "gpt-5.6-sol"]
    result = run_ui(provider, "out.initial=state();selectSpawnModel('gpt-6-luna');out.chosen=state();")
    assert result["initial"]["payload"]["model"] == ""
    assert result["initial"]["launchDisabled"]
    assert result["initial"]["status"] == "select a model for this provider"
    assert result["chosen"]["payload"]["model"] == "gpt-6-luna"
    assert not result["chosen"]["launchDisabled"]


def test_invalid_allowlist_keeps_provider_visible_and_blocks_launch(provider):
    provider["models"] = []
    provider["model_error"] = "AGENTSTACK_CODEX_MODELS contains invalid model IDs"
    result = run_ui(provider, "out.state=state();out.providers=spmProviders.map(x=>x.id);out.error=SPM('spm-models').innerHTML;")
    assert result["providers"] == ["codex"]
    assert result["state"]["launchDisabled"]
    assert provider["model_error"] in result["error"]


def test_unknown_metadata_omits_effort_from_payload(provider):
    provider["models"].append("gpt-future")
    provider["model_efforts"]["gpt-future"] = []
    provider["model_effort_defaults"]["gpt-future"] = ""
    result = run_ui(provider, """
selectSpawnModel('gpt-future');out.state=state();out.hidden=SPM('spm-effort-row').hidden;
out.unsupported=SPM('spm-efforts').querySelector('.effort-not-supported').textContent;
""")
    assert result["state"]["payload"]["model"] == "gpt-future"
    assert "effort" not in result["state"]["payload"]
    # The slider keeps its row visible even when the catalog offers no effort.
    assert result["hidden"] is False and result["unsupported"] == "Not supported"
    assert not result["state"]["launchDisabled"]


def test_supported_effort_survives_model_change(provider):
    result = run_ui(provider, "selectSpawnModel('gpt-6.1-sol');chooseEffort('high');selectSpawnModel('gpt-6-luna');out.state=state();out.note=SPM('spm-engine-note').textContent;")
    assert result["state"]["payload"]["effort"] == "high"
    assert "gpt-6-luna" in result["note"] and "high" in result["note"]


def test_effort_slider_distinguishes_unobserved_live_values_from_defaults(provider):
    result = run_ui(provider, """
const host=makeEl('effort'),levels=['low','high','xhigh'];
function label(){
  return [host.querySelector('.effort-value').textContent,
          host.querySelector('.effort-range').attrs['aria-valuetext']];
}
out.labels=[{}, {value:null}, {value:''}, {value:'  '}, {value:'default'},
            {value:'xhigh'}, {live:false,value:null}].map(options=>{
  EffortSlider.mount(host,{levels,live:true,...options});
  return label();
});
out.commits=[];
EffortSlider.mount(host,{levels,live:true,onCommit:value=>out.commits.push(value)});
const input=host.querySelector('.effort-range');
input.value=1;
input.dispatchEvent({type:'input'});
out.selected=label();
input.dispatchEvent({type:'change'});
""")
    expected = ["Not observed"] * 4 + ["Default", "X-high", "Default"]
    assert result["labels"] == [[label, label] for label in expected]
    assert result["selected"] == ["High", "High"]
    assert result["commits"] == ["high"]


def test_auto_selected_effort_does_not_replace_the_next_model_default(provider):
    provider["models"].append("gpt-lite")
    provider["model_efforts"]["gpt-lite"] = ["low", "medium"]
    provider["model_effort_defaults"]["gpt-lite"] = "low"
    result = run_ui(provider, "selectSpawnModel('gpt-lite');out.lite=state();selectSpawnModel('gpt-6.1-sol');out.sol=state();")
    assert result["lite"]["payload"]["effort"] == "low"
    assert result["sol"]["payload"]["effort"] == "xhigh"


def test_codex_overflow_models_sit_behind_the_more_models_fold(provider):
    result = run_ui(provider, """
out.initial=state();out.html=SPM('spm-models').innerHTML;
selectSpawnModel('gpt-5.6-sol');out.folded=state();
""")
    front, _, fold = result["html"].partition('<details class="spm-models-overflow">')
    assert "more models · 2" in fold
    assert 'data-model="gpt-5.6-sol"' in fold and 'data-model="gpt-5.6-luna"' in fold
    for model in ("gpt-6.1-sol", "gpt-6-sol", "gpt-6-astra", "gpt-6-luna", "gpt-5.6-terra"):
        assert f'data-model="{model}"' in front
    assert result["initial"]["payload"]["model"] == codex_models.DEFAULT_MODEL
    assert result["folded"]["payload"]["model"] == "gpt-5.6-sol"


def test_invalid_defaults_are_visible_but_explicit_choices_work(monkeypatch, installed_codex):
    monkeypatch.setenv("AGENTSTACK_CODEX_DEFAULT_MODEL", "bad!")
    monkeypatch.setenv("AGENTSTACK_CODEX_DEFAULT_EFFORT", "bad")
    provider = codex_models.provider_catalog()
    result = run_ui(provider, """
out.initial=state();out.note=SPM('spm-model-note').textContent;
selectSpawnModel('gpt-6-sol');out.model=state();chooseEffort('high');out.explicit=state();
""")
    assert result["initial"]["launchDisabled"]
    assert "AGENTSTACK_CODEX_DEFAULT_MODEL" in result["note"]
    assert "AGENTSTACK_CODEX_DEFAULT_EFFORT" in result["note"]
    assert result["model"]["launchDisabled"]
    assert not result["explicit"]["launchDisabled"]
    assert result["explicit"]["payload"]["effort"] == "high"
    catalog = codex_models.resolve_catalog()
    model = codex_models.normalize_model(result["explicit"]["payload"]["model"], catalog=catalog)
    assert codex_models.resolve_effort(model, "high", catalog) == "high"
