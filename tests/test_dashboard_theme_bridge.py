from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "dashboard" / "index.html"
THEME_AXIS_NAMES = (
    "dim-contrast",
    "small-text",
    "tracking",
    "glow",
    "background",
)




def _theme_bridge_cases() -> dict:
    html = INDEX.read_text(encoding="utf-8")
    match = re.search(
        r"(const THEME_AXIS_IDS=Object\.freeze\(\[.*?\n\})"
        r"\nfunction initialDashboardRoute",
        html,
        re.DOTALL,
    )
    assert match, "theme message validation must remain standalone and testable"
    harness = r"""
const parentWindow={name:'parent'};
const allowedEvent={source:parentWindow,origin:'http://dashboard.test'};
const axes=[...THEME_AXIS_NAMES];
const accepted=axes.map(axis=>({
  zero:normalizeThemeAxisMessage({type:'agentstack-theme-axis',version:1,axis,value:0}),
  tiny:normalizeThemeAxisMessage({type:'agentstack-theme-axis',version:1,axis,value:Number.MIN_VALUE}),
  fraction:normalizeThemeAxisMessage({type:'agentstack-theme-axis',version:1,axis,value:0.3333}),
  one:normalizeThemeAxisMessage({type:'agentstack-theme-axis',version:1,axis,value:1}),
  reset:normalizeThemeAxisMessage({type:'agentstack-theme-axis',version:1,axis,value:null})
}));
const rejected=[
  null,
  {type:'other',version:1,axis:'glow',value:1},
  {type:'agentstack-theme-axis',version:2,axis:'glow',value:1},
  {type:'agentstack-theme-axis',version:1,axis:'unknown',value:1},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:-0.001},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:1.001},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:'1'},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:NaN},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:Infinity}
].map(normalizeThemeAxisMessage);
const errors=[
  {type:'other',version:1,axis:'glow',value:1},
  {type:'agentstack-theme-axis',version:2,axis:'glow',value:1},
  {type:'agentstack-theme-axis',version:1,axis:'unknown',value:1},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:-0.001},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:1.001},
  {type:'agentstack-theme-axis',version:1,axis:'glow',value:'1'}
].map(themeAxisMessageError);
const guards={
  allowed:themeAxisMessageAllowed(allowedEvent,true,parentWindow,'http://dashboard.test'),
  topLevel:themeAxisMessageAllowed(allowedEvent,false,parentWindow,'http://dashboard.test'),
  wrongSource:themeAxisMessageAllowed({...allowedEvent,source:{}},true,parentWindow,'http://dashboard.test'),
  wrongOrigin:themeAxisMessageAllowed({...allowedEvent,origin:'http://other.test'},true,parentWindow,'http://dashboard.test')
};
const mix=themeAxisColorMix('#000','#fff',0.3333);
const shadow=attenuateThemeShadow(
  'rgba(10, 100, 200, 0.5) 0px 0px 5px, '
  +'rgb(1, 2, 3) 0px 0px 2px, rgba(200, 20, 20, 0.5) 0px 2px 4px',0.4
);
const profileValues=(small=null,tracking=null)=>({
  'dim-contrast':null,'small-text':small,tracking,glow:null,background:null
});
const profiles={
  accepted:[
    {type:'agentstack-theme-profile',version:1,requestId:'reset',values:profileValues()},
    {type:'agentstack-theme-profile',version:1,requestId:'small',values:profileValues(.25)},
    {type:'agentstack-theme-profile',version:1,requestId:'tracking',values:profileValues(null,.5)},
    {type:'agentstack-theme-profile',version:1,requestId:'both',values:profileValues(.75,1)},
    {type:'agentstack-theme-profile',version:1,requestId:'legacy',values:{
      ...profileValues(),'dim-contrast':.5}}
  ].map(value=>themeProfileValuesError(value.values)),
  errors:[
    {type:'agentstack-theme-profile',version:1,requestId:'missing',values:{tracking:.5}},
    {type:'agentstack-theme-profile',version:1,requestId:'extra',values:{
      ...profileValues(),extra:null}},
    {type:'agentstack-theme-profile',version:1,requestId:'mixed',values:{
      ...profileValues(.5),'dim-contrast':.5}},
    {type:'agentstack-theme-profile',version:1,requestId:'range',values:profileValues(1.001)}
  ].map(value=>themeProfileValuesError(value.values))
};
process.stdout.write(JSON.stringify({axes,accepted,rejected,errors,guards,mix,shadow,profiles}));
"""
    result = subprocess.run(
        ["node", "-e", match.group(1) + "\n" + harness],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    return json.loads(result.stdout)


def _theme_bridge_source() -> str:
    html = INDEX.read_text(encoding="utf-8")
    match = re.search(
        r"(const THEME_AXIS_IDS=Object\.freeze\(\[.*?\n\})"
        r"\nfunction initialDashboardRoute",
        html,
        re.DOTALL,
    )
    assert match, "theme derivations must remain standalone and testable"
    return match.group(1)


def test_theme_axis_bridge_validates_schema_source_and_origin():
    cases = _theme_bridge_cases()
    assert cases["axes"] == [
        "dim-contrast",
        "small-text",
        "tracking",
        "glow",
        "background",
    ]
    for axis, values in zip(cases["axes"], cases["accepted"], strict=True):
        assert values == {
            "zero": {"axis": axis, "value": 0},
            "tiny": {"axis": axis, "value": 5e-324},
            "fraction": {"axis": axis, "value": 0.3333},
            "one": {"axis": axis, "value": 1},
            "reset": {"axis": axis, "value": None},
        }
    assert cases["rejected"] == [
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        None,
    ]
    assert cases["errors"] == [
        "invalid-message",
        "unsupported-version",
        "unknown-axis",
        "invalid-value",
        "invalid-value",
        "invalid-value",
    ]
    assert cases["guards"] == {
        "allowed": True,
        "topLevel": False,
        "wrongSource": False,
        "wrongOrigin": False,
    }
    assert cases["profiles"]["accepted"] == [None] * 5
    assert cases["profiles"]["errors"] == [
        "invalid-values", "invalid-values", "invalid-profile-combination", "invalid-value",
    ]



def test_theme_axis_out_of_range_reject_preserves_last_valid_state():
    html = INDEX.read_text(encoding="utf-8")
    apply_message = re.search(
        r"(async function applyThemeAxisMessage\(data\)\{.*?\n\})",
        html,
        re.DOTALL,
    )
    assert apply_message, "theme message application must remain testable"
    harness = r"""
let state={axis:null,value:null};
const applied=[];
function applyThemeAxis(axis,value){
  state={axis,value};
  applied.push({...state});
  return {ok:true};
}
(async()=>{
  const valid=await applyThemeAxisMessage({
    type:'agentstack-theme-axis',version:1,axis:'background',value:0.4
  });
  const below=await applyThemeAxisMessage({
    type:'agentstack-theme-axis',version:1,axis:'background',value:-0.001
  });
  const above=await applyThemeAxisMessage({
    type:'agentstack-theme-axis',version:1,axis:'background',value:1.001
  });
  process.stdout.write(JSON.stringify({valid,below,above,state,applied}));
})().catch(error=>{console.error(error);process.exit(1);});
"""
    result = subprocess.run(
        [
            "node",
            "-e",
            _theme_bridge_source() + "\n" + apply_message.group(1) + "\n" + harness,
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert json.loads(result.stdout) == {
        "valid": {"ok": True},
        "below": {"ok": False, "reason": "invalid-value"},
        "above": {"ok": False, "reason": "invalid-value"},
        "state": {"axis": "background", "value": 0.4},
        "applied": [{"axis": "background", "value": 0.4}],
    }


def _dashboard_function(name: str) -> str:
    match = re.search(
        rf"^function {name}\(.*?^\}}", INDEX.read_text(encoding="utf-8"),
        re.DOTALL | re.MULTILINE,
    )
    assert match, f"{name} must remain testable"
    return match.group(0)


def test_theme_axis_apply_failure_restores_the_previous_profile():
    functions = "\n".join(_dashboard_function(name) for name in (
        "emptyThemeProfileValues",
        "themeProfileActiveAxes",
        "themeProfileMutationUnit",
        "themeProfileMutationError",
        "renderThemeAxis",
        "evaluateThemeProfileCandidate",
        "renderThemeProfileValues",
        "applyThemeProfile",
        "applyThemeAxis",
    ))
    # Only the parts that touch the page are replaced. `drawn` is what the page
    # shows and `activeThemeProfileValues` is what the dashboard reports.
    harness = r"""
let activeThemeProfileValues=emptyThemeProfileValues(),activeThemeProfileAxes={};
let drawn=null,contrast=null,shortfall=0;
const THEME_AXIS_TOKEN_ENDPOINTS={'dim-contrast':{}};
const document={body:{}},getComputedStyle=()=>({color:''});
const suspendThemeAxisMotion=()=>({remove(){}});
const themeAxisElements=()=>[],themeAxisSnapshots=()=>[];
const themeAxisTokenValues=()=>({base:{},overrides:{'--ink-dim':'#fff'}});
const validateThemeAxisContrast=()=>contrast;
function restoreThemeAxisOverrides(){drawn=null;}
function setActiveThemeProfile(values,axes={}){
  activeThemeProfileValues={...values};activeThemeProfileAxes=axes;
}
function addThemeAxisRootRule(overrides){drawn={...overrides};return 1;}
function renderThemeTextProfile(_snapshots,values){
  drawn=Object.fromEntries(Object.entries(values).filter(([,value])=>value!==null));
  const missing=shortfall;shortfall=0;
  return Object.fromEntries(Object.keys(drawn).map(axis=>
    [axis,{expected:3,affected:3-missing}]));
}
const snapshot=result=>({ok:result.ok,reason:result.reason,drawn,
  values:Object.fromEntries(Object.entries(activeThemeProfileValues)
    .filter(([,value])=>value!==null)),axes:Object.keys(activeThemeProfileAxes)});
const applied=snapshot(applyThemeAxis('small-text',.5));
contrast='contrast-regression:--ink-dim/--bg';
const rejectedBeforeDrawing=snapshot(applyThemeAxis('dim-contrast',1));
contrast=null;shortfall=1;
const rejectedAfterDrawing=snapshot(applyThemeAxis('tracking',1));
const next=snapshot(applyThemeAxis('dim-contrast',1));
process.stdout.write(JSON.stringify({
  applied,rejectedBeforeDrawing,rejectedAfterDrawing,next}));
"""
    result = subprocess.run(
        ["node", "-e", "\n".join((_theme_bridge_source(), functions, harness))],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    previous = {
        "drawn": {"small-text": 0.5},
        "values": {"small-text": 0.5},
        "axes": ["small-text"],
    }
    assert json.loads(result.stdout) == {
        "applied": {"ok": True, "reason": None, **previous},
        "rejectedBeforeDrawing": {
            "ok": False, "reason": "contrast-regression:--ink-dim/--bg", **previous,
        },
        "rejectedAfterDrawing": {"ok": False, "reason": "partial-axis:2/3", **previous},
        "next": {
            "ok": True,
            "reason": None,
            "drawn": {"--ink-dim": "#fff"},
            "values": {"dim-contrast": 1},
            "axes": ["dim-contrast"],
        },
    }


def test_theme_axis_derivations_are_deterministic():
    cases = _theme_bridge_cases()
    assert cases["mix"] == "rgba(54.105, 54.105, 54.105, 1)"
    assert cases["shadow"] == (
        "rgba(10, 100, 200, 0.34) 0px 0px 3.5px, "
        "rgb(1, 2, 3) 0px 0px 2px, rgba(200, 20, 20, 0.5) 0px 2px 4px"
    )


def test_glow_axis_only_dims_emissive_and_state_effects():
    cases = [
        [".node", "0 0 14px rgba(255, 176, 46, 0.45)", "emissive", True],
        [".bay.st-work", "0 0 8px rgba(255, 90, 77, 0.4)", "state", True],
        ["button:focus-visible", "0 0 8px rgba(255, 176, 46, 0.4)", "focus", False],
        [".panel", "0 12px 40px rgba(0, 0, 0, 0.5)", "elevation", False],
        [".ring", "0 0 0 2px rgba(255, 176, 46, 0.4)", "elevation", False],
    ]
    harness = f"""
const cases={json.dumps(cases)};
const classified=cases.map(([selector,component])=>{{
  const {{category,mutable}}=themeAxisEffectComponent(selector,component);
  return [selector,component,category,mutable];
}});
const colored=transformThemeRadialGradient('radial-gradient(circle, rgba(255, 176, 46, 0.5), transparent)',1);
const neutral=transformThemeRadialGradient('radial-gradient(circle, rgba(0, 0, 0, 0.5), transparent)',1);
process.stdout.write(JSON.stringify({{classified,colored,neutral}}));
"""
    result = subprocess.run(
        ["node", "-e", _theme_bridge_source() + "\n" + harness],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert json.loads(result.stdout) == {
        "classified": cases,
        "colored": {
            "value": "radial-gradient(circle, rgba(255, 176, 46, 0.1), transparent)",
            "expected": 1,
            "applied": 1,
        },
        "neutral": {
            "value": "radial-gradient(circle, rgba(0, 0, 0, 0.5), transparent)",
            "expected": 0,
            "applied": 0,
        },
    }


def test_theme_axis_default_is_unapplied_and_reset_is_reversible():
    html = INDEX.read_text(encoding="utf-8")
    assert "<html data-agentstack-theme-axis" not in html
    assert "<body data-agentstack-theme-axis" not in html
    legacy_apply = re.search(
        r"function applyThemeAxis\(axis,value\)\{.*?\n\}", html, re.DOTALL
    )
    assert legacy_apply
    assert "const values=emptyThemeProfileValues()" in legacy_apply.group(0)
    assert "if(value!==null)values[axis]=value" in legacy_apply.group(0)
    assert "const profile=applyThemeProfile(values)" in legacy_apply.group(0)
    assert "if(themeAxisStyleNode){themeAxisStyleNode.remove();themeAxisStyleNode=null;}" in html
    assert re.search(
        r"restoreThemeAxisOverrides\(\);setActiveThemeProfile\(emptyThemeProfileValues\(\)\);",
        html,
    )
    assert "event.source===parentWindow" in html
    assert "event.origin===expectedOrigin" in html
    assert "observeThemeProfileAdditions(activeThemeProfileValues)" in html
    assert "themeAxisObserver.observe(document.body,{childList:true,subtree:true});" in html
