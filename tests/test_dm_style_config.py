from app.config import AppConfig
from app.dm_style import build_danmaku_obs_url, config_style_values, normalize_dm_style, style_preset, widget_style_config


def test_style_preset_and_normalize():
    assert normalize_dm_style("classic") == "classic"
    assert normalize_dm_style("fly") == "fly"
    assert normalize_dm_style("bogus") == "classic"
    preset = style_preset("classic")
    assert preset["stroke"] is True
    assert preset["name_color"] == "#ffe600"


def test_config_style_and_obs_url():
    cfg = AppConfig.from_dict({"dm_style": "fly", "dm_bg_opacity": 30})
    vals = config_style_values(cfg)
    assert vals["style"] == "fly" and vals["bg_opacity"] == 30
    wcfg = widget_style_config(cfg)
    assert wcfg["bg_opacity"] == 0.3
    url = build_danmaku_obs_url("http://127.0.0.1:8000/overlay", cfg)
    assert url.startswith("http://127.0.0.1:8000/danmaku?")
    assert "style=fly" in url and "bgalpha=0.3" in url and "stroke=1" in url
