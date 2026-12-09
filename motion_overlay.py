# motion_overlay.py
# Groq-Directed Edit Choreography + Local Playwright HTML/CSS/SVG Kinetic Overlay Renderer

import hashlib
import html as html_lib
import json
import os
import re
import subprocess
import threading
from pathlib import Path

try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None


# ============================================================
# EDIT STYLE PRESETS
# ============================================================

EDIT_STYLES = {
    "thriller": {
        "name": "Thriller / Noir Mystery",
        "accent": "#F5B942",
        "accent_alt": "#E63946",
        "text_main": "#F7F5F0",
        "text_dim": "rgba(247, 245, 240, 0.58)",
        "card_bg": "rgba(10, 12, 18, 0.80)",
        "card_border": "rgba(245, 185, 66, 0.45)",
        "caption_bg": "rgba(8, 9, 14, 0.72)",
        "grade": "warm_noir",
        "vignette": "PI/5",
        "grain": True,
        "enable_graphics": True,
    },
    "explainer": {
        "name": "Modern Explainer / Tech",
        "accent": "#38BDF8",
        "accent_alt": "#818CF8",
        "text_main": "#FFFFFF",
        "text_dim": "rgba(255, 255, 255, 0.56)",
        "card_bg": "rgba(13, 19, 33, 0.82)",
        "card_border": "rgba(56, 189, 248, 0.50)",
        "caption_bg": "rgba(10, 15, 28, 0.72)",
        "grade": "crisp_edu",
        "vignette": "PI/8",
        "grain": False,
        "enable_graphics": True,
    },
    "documentary": {
        "name": "Cinematic Documentary",
        "accent": "#E09F3E",
        "accent_alt": "#9E2A2B",
        "text_main": "#F4F1EA",
        "text_dim": "rgba(244, 241, 234, 0.60)",
        "card_bg": "rgba(18, 18, 18, 0.80)",
        "card_border": "rgba(224, 159, 62, 0.42)",
        "caption_bg": "rgba(14, 14, 14, 0.72)",
        "grade": "warm_doc",
        "vignette": "PI/6",
        "grain": False,
        "enable_graphics": True,
    },
    "classic": {
        "name": "Classic Minimal (Captions Only)",
        "accent": "#F5B942",
        "accent_alt": "#FFFFFF",
        "text_main": "#F7F5F0",
        "text_dim": "rgba(247, 245, 240, 0.65)",
        "card_bg": "rgba(10, 10, 10, 0.78)",
        "card_border": "rgba(255, 255, 255, 0.25)",
        "caption_bg": "rgba(8, 8, 8, 0.70)",
        "grade": "neutral",
        "vignette": "PI/8",
        "grain": False,
        "enable_graphics": False,
    },
}

VALID_CAMERAS = (
    "dolly_in",
    "dolly_out",
    "pan_left",
    "pan_right",
    "punch_in",
    "handheld_drift",
)
VALID_TRANSITIONS = ("cut", "dip_black", "flash_cut")
VALID_OVERLAY_TYPES = (
    "none",
    "location_badge",
    "clue_callout",
    "keyword_pop",
    "info_card",
    "custom_svg",
)


def is_playwright_available():
    return sync_playwright is not None


def _extract_json_dict(raw_text):
    if not raw_text:
        return None
    cleaned = re.sub(r"<think>.*?</think>", "", raw_text, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.IGNORECASE | re.MULTILINE).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        s = cleaned.find("{")
        e = cleaned.rfind("}")
        if s != -1 and e > s:
            return json.loads(cleaned[s:e + 1])
        raise


def resolve_auto_edit_style(title, topic, groq_client=None, groq_model=None):
    combined = f"{title} {topic}".lower()
    if groq_client is not None:
        try:
            prompt = (
                f"Title: {title}\nTopic: {topic}\n\n"
                "Choose the single best visual editing style from: thriller, explainer, documentary.\n"
                'Return strictly JSON: {"edit_style": "thriller|explainer|documentary"}'
            )
            req = {
                "model": groq_model or "openai/gpt-oss-120b",
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.0,
                "max_tokens": 120,
                "response_format": {"type": "json_object"},
            }
            comp = groq_client.chat.completions.create(**req)
            parsed = _extract_json_dict(comp.choices[0].message.content)
            chosen = str((parsed or {}).get("edit_style", "")).strip().lower()
            if chosen in ("thriller", "explainer", "documentary"):
                return chosen
        except Exception:
            pass

    thriller_kw = ("murder", "mystery", "crime", "suspect", "thriller", "killer", "कत्ल", "राज़", "संदिग्ध", "horror")
    doc_kw = ("history", "biography", "case study", "true story", "documentary", "war", "empire")
    if any(k in combined for k in thriller_kw):
        return "thriller"
    if any(k in combined for k in doc_kw):
        return "documentary"
    return "explainer"


def _fallback_beat_edit_plan(beat_index, beat, clips, edit_style):
    is_bridge = bool(beat.get("is_scene_bridge", False))
    cycle = ["dolly_in", "pan_right", "handheld_drift", "dolly_out", "pan_left", "punch_in"]
    clip_motions = []
    for c_idx, clip in enumerate(clips):
        cid = clip.get("clip_id", f"C{c_idx + 1:04d}")
        cam = cycle[(beat_index * 3 + c_idx) % len(cycle)]
        clip_motions.append({"clip_id": cid, "camera": cam, "speed": "medium"})

    transition = "dip_black" if is_bridge else ("flash_cut" if beat_index == 1 else "cut")
    return {
        "beat_transition": transition,
        "color_grade": EDIT_STYLES.get(edit_style, EDIT_STYLES["explainer"])["grade"],
        "editorial_sfx": "whoosh" if transition != "cut" else "none",
        "clip_motions": clip_motions,
        "overlay": {"type": "none"},
    }


def sanitize_svg_markup(svg_text):
    if not svg_text or "<svg" not in svg_text.lower():
        return ""
    cleaned = re.sub(r"<script[\s\S]*?</script>", "", svg_text, flags=re.IGNORECASE)
    cleaned = re.sub(r"<foreignObject[\s\S]*?</foreignObject>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\son\w+\s*=\s*(['\"]).*?\1", "", cleaned, flags=re.IGNORECASE)
    return cleaned.strip()


def generate_beat_edit_plan(
    beat_index,
    beat,
    clips,
    edit_style,
    title,
    topic,
    cache_dir,
    prev_overlay_type="none",
    groq_client=None,
    groq_model=None,
):
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    beat_id = beat.get("beat_id", f"B{beat_index:04d}")

    if groq_client is None:
        return _fallback_beat_edit_plan(beat_index, beat, clips, edit_style)

    clip_summary = [
        {
            "clip_id": c.get("clip_id", f"C{idx + 1:04d}"),
            "spoken_text": c.get("spoken_text", ""),
            "scene_context": c.get("scene_context", ""),
        }
        for idx, c in enumerate(clips)
    ]

    sig = hashlib.md5(
        json.dumps(
            {
                "v": "edit_dir_v1",
                "model": groq_model,
                "style": edit_style,
                "beat_id": beat_id,
                "narration": beat.get("narration", ""),
                "bridge": bool(beat.get("is_scene_bridge", False)),
                "clips": clip_summary,
                "prev_ov": prev_overlay_type,
            },
            ensure_ascii=False,
        ).encode("utf-8")
    ).hexdigest()
    cache_file = cache_dir / f"edit_{beat_id}_{sig[:12]}.json"
    if cache_file.exists():
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except Exception:
            pass

    style_info = EDIT_STYLES.get(edit_style, EDIT_STYLES["explainer"])
    allow_graphics = style_info["enable_graphics"]

    system_prompt = (
        "You are a senior short-form Video Editor & Motion Graphics Director.\n"
        "Choreograph dynamic camera motion, editorial transitions, and tasteful HTML/SVG overlays for ONE beat.\n\n"
        "CAMERA PRESETS per clip:\n"
        "- 'dolly_in': steady push-in on focal clues, tension, or portraits\n"
        "- 'dolly_out': pull back to reveal wide setting/context\n"
        "- 'pan_left' / 'pan_right': smooth horizontal glide across wide environments\n"
        "- 'punch_in': snappy zoom punch for shocking reveals, keywords, or impact moments\n"
        "- 'handheld_drift': subtle organic sway for action, suspense, or danger\n"
        "Vary camera presets across consecutive clips—never use the exact same camera on all clips.\n\n"
        "TRANSITIONS (applied at the START of the beat):\n"
        "- 'cut': clean direct cut (default inside same scene)\n"
        "- 'flash_cut': brief bright exposure flash for sudden reveals/twists\n"
        "- 'dip_black': brief dip from black when scene/time jumps (good after scene bridges)\n\n"
        "HTML/SVG OVERLAYS (choose AT MOST ONE tasteful graphic per beat, or 'none' if visuals speak alone):\n"
        + (
            "- 'none': clean image + kinetic captions only (use on ~40% of beats so screen doesn't feel cluttered)\n"
            "- 'location_badge': animated top pill badge with glowing dot & SVG underline (great for time/place like '9:30 PM • UPPER DECK')\n"
            "- 'clue_callout': animated SVG target ring + leader line + label box (great for close-up clues/objects, set target_x/target_y 0.25..0.75)\n"
            "- 'keyword_pop': bold dramatic headline pop in upper/mid screen with SVG accent bars (keep title <= 3 words!)\n"
            "- 'info_card': sleek floating card with 2-3 crisp short bullets (great for suspect lists, explainer steps, rules)\n"
            "- 'custom_svg': minimalist animated vector diagram (for explainer/concept flow only; provide clean <svg viewBox='0 0 600 220'>...</svg> using stroke='#fff' or accent color, fill='none', stroke-width='3')\n"
            if allow_graphics
            else "- Only return type='none' because style is classic.\n"
        )
        + f"\nPrevious beat used overlay='{prev_overlay_type}'. Avoid repeating the exact same overlay type back-to-back.\n"
        "Keep overlay text super concise (2-5 words) in the SAME language/script as the narration (or short crisp English labels for badges).\n\n"
        "Return strictly valid JSON:\n"
        "{\n"
        '  "beat_transition": "cut|dip_black|flash_cut",\n'
        '  "editorial_sfx": "none|whoosh|impact|ui_pop",\n'
        '  "clip_motions": [\n'
        '    {"clip_id": "C0001", "camera": "dolly_out", "speed": "medium"}\n'
        "  ],\n"
        '  "overlay": {\n'
        '    "type": "none|location_badge|clue_callout|keyword_pop|info_card|custom_svg",\n'
        '    "clip_index": 0,\n'
        '    "badge_tag": "optional short tag",\n'
        '    "title": "short 2-4 word title",\n'
        '    "subtitle": "optional short detail",\n'
        '    "items": ["optional bullet 1", "bullet 2"],\n'
        '    "target_x": 0.52,\n'
        '    "target_y": 0.48,\n'
        '    "svg_markup": ""\n'
        "  }\n"
        "}"
    )

    user_prompt = (
        f"Project Title: {title}\n"
        f"Topic: {topic}\n"
        f"Edit Style: {edit_style} ({style_info['name']})\n"
        f"Beat {beat_id} (is_scene_bridge={bool(beat.get('is_scene_bridge', False))}):\n"
        f"Narration: {beat.get('narration', '')}\n"
        f"Clips:\n{json.dumps(clip_summary, ensure_ascii=False, indent=2)}"
    )

    extra_kwargs = {}
    if groq_model and "gpt-oss" in groq_model.lower():
        extra_kwargs["reasoning_effort"] = "low"

    data = None
    for use_json_mode in (True, False):
        req = {
            "model": groq_model or "openai/gpt-oss-120b",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0.25,
            "max_tokens": 1400,
            **extra_kwargs,
        }
        if use_json_mode:
            req["response_format"] = {"type": "json_object"}
        try:
            comp = groq_client.chat.completions.create(**req)
            data = _extract_json_dict(comp.choices[0].message.content)
            if isinstance(data, dict):
                break
        except Exception as exc:
            if "reasoning_effort" in str(exc):
                extra_kwargs.pop("reasoning_effort", None)
            continue

    if not isinstance(data, dict):
        return _fallback_beat_edit_plan(beat_index, beat, clips, edit_style)

    # Validate & normalize
    fb = _fallback_beat_edit_plan(beat_index, beat, clips, edit_style)
    tr = str(data.get("beat_transition", fb["beat_transition"])).lower()
    if tr not in VALID_TRANSITIONS:
        tr = fb["beat_transition"]

    ed_sfx = str(data.get("editorial_sfx", "none")).lower()
    if ed_sfx not in ("none", "whoosh", "impact", "ui_pop"):
        ed_sfx = "none"

    raw_motions = {
        str(m.get("clip_id", "")): m
        for m in (data.get("clip_motions") or [])
        if isinstance(m, dict)
    }
    norm_motions = []
    for idx, clip in enumerate(clips):
        cid = clip.get("clip_id", f"C{idx + 1:04d}")
        m = raw_motions.get(cid, {})
        cam = str(m.get("camera", fb["clip_motions"][idx]["camera"])).lower()
        if cam not in VALID_CAMERAS:
            cam = fb["clip_motions"][idx]["camera"]
        spd = str(m.get("speed", "medium")).lower()
        if spd not in ("slow", "medium", "fast"):
            spd = "medium"
        norm_motions.append({"clip_id": cid, "camera": cam, "speed": spd})

    ov = data.get("overlay") if isinstance(data.get("overlay"), dict) else {}
    ov_type = str(ov.get("type", "none")).lower()
    if not allow_graphics or ov_type not in VALID_OVERLAY_TYPES:
        ov_type = "none"

    clean_ov = {
        "type": ov_type,
        "clip_index": max(0, min(len(clips) - 1, int(ov.get("clip_index") or 0))),
        "badge_tag": str(ov.get("badge_tag") or "")[:40],
        "title": str(ov.get("title") or "")[:64],
        "subtitle": str(ov.get("subtitle") or "")[:90],
        "items": [str(it)[:64] for it in (ov.get("items") or [])[:4]],
        "target_x": float(min(0.82, max(0.18, float(ov.get("target_x") or 0.5)))),
        "target_y": float(min(0.70, max(0.22, float(ov.get("target_y") or 0.45)))),
        "svg_markup": sanitize_svg_markup(str(ov.get("svg_markup") or "")) if ov_type == "custom_svg" else "",
    }
    if ov_type == "custom_svg" and not clean_ov["svg_markup"]:
        clean_ov["type"] = "none"

    result = {
        "beat_transition": tr,
        "color_grade": style_info["grade"],
        "editorial_sfx": ed_sfx,
        "clip_motions": norm_motions,
        "overlay": clean_ov,
    }
    cache_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


# ============================================================
# TIMELINE BUILDER FOR KINETIC CAPTIONS & GRAPHIC EVENTS
# ============================================================

def build_caption_chunks(words_timeline, max_chars=34, max_words=5):
    """Groups word_timeline entries [{word, start_s, end_s}] into readable kinetic caption chunks."""
    if not words_timeline:
        return []

    chunks = []
    curr = []
    curr_chars = 0

    for w_obj in words_timeline:
        w = w_obj["word"]
        added = len(w) + (1 if curr else 0)
        if curr and (len(curr) >= max_words or curr_chars + added > max_chars):
            chunks.append({
                "start": curr[0]["start_s"],
                "end": curr[-1]["end_s"],
                "words": curr,
            })
            curr = []
            curr_chars = 0

        curr.append(w_obj)
        curr_chars += len(w) + (1 if len(curr) > 1 else 0)

        if w.endswith(("।", ".", "!", "?", "—", ",")) and len(curr) >= 2:
            chunks.append({
                "start": curr[0]["start_s"],
                "end": curr[-1]["end_s"],
                "words": curr,
            })
            curr = []
            curr_chars = 0

    if curr:
        chunks.append({
            "start": curr[0]["start_s"],
            "end": curr[-1]["end_s"],
            "words": curr,
        })

    # Smooth small gaps between consecutive chunks so captions don't flicker off mid-sentence
    for i in range(len(chunks) - 1):
        gap = chunks[i + 1]["start"] - chunks[i]["end"]
        if 0.0 < gap < 0.35:
            chunks[i]["end"] = chunks[i + 1]["start"]
    if chunks:
        chunks[-1]["end"] += 0.18

    return chunks


# ============================================================
# SELF-CONTAINED DETERMINISTIC HTML/CSS/SVG OVERLAY TEMPLATE
# ============================================================

def _build_overlay_html(width, height, style_cfg, caption_chunks, graphic_events, sub_bottom_margin):
    is_portrait = height > width
    cap_font_size = 50 if is_portrait else 44
    cap_max_w = int(width * 0.88)

    payload_json = json.dumps(
        {
            "width": width,
            "height": height,
            "style": style_cfg,
            "captions": caption_chunks,
            "graphics": graphic_events,
        },
        ensure_ascii=False,
    )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: {width}px;
    height: {height}px;
    overflow: hidden;
    background: transparent !important;
    font-family: "Nirmala UI", "Noto Sans Devanagari", "Kohinoor Devanagari", "Segoe UI", "Inter", system-ui, sans-serif;
    -webkit-font-smoothing: antialiased;
  }}
  #stage {{
    position: relative;
    width: {width}px;
    height: {height}px;
    background: transparent;
  }}

  /* KINETIC CAPTION LAYER */
  #caption-wrap {{
    position: absolute;
    left: 50%;
    bottom: {sub_bottom_margin}px;
    transform: translateX(-50%);
    width: {cap_max_w}px;
    display: flex;
    justify-content: center;
    pointer-events: none;
  }}
  #caption-box {{
    display: inline-flex;
    flex-wrap: wrap;
    justify-content: center;
    align-items: center;
    gap: 8px 13px;
    padding: 14px 26px;
    border-radius: 18px;
    background: {style_cfg["caption_bg"]};
    border: 1px solid rgba(255,255,255,0.12);
    box-shadow: 0 12px 34px rgba(0, 0, 0, 0.55);
    backdrop-filter: blur(8px);
    opacity: 0;
  }}
  .cap-word {{
    font-size: {cap_font_size}px;
    font-weight: 800;
    line-height: 1.28;
    letter-spacing: 0.01em;
    color: {style_cfg["text_dim"]};
    text-shadow: 0 3px 10px rgba(0,0,0,0.85);
    transform-origin: center center;
    display: inline-block;
    will-change: transform, color, opacity;
  }}
  .cap-word.spoken {{
    color: {style_cfg["text_main"]};
  }}
  .cap-word.active {{
    color: {style_cfg["accent"]};
    text-shadow: 0 0 18px {style_cfg["accent"]}66, 0 3px 10px rgba(0,0,0,0.95);
  }}

  /* DYNAMIC GRAPHICS LAYER */
  #gfx-layer {{
    position: absolute;
    inset: 0;
    pointer-events: none;
  }}

  /* 1. LOCATION / TIME BADGE */
  .loc-badge {{
    position: absolute;
    top: {96 if is_portrait else 54}px;
    left: {56 if is_portrait else 64}px;
    max-width: {int(width * 0.78)}px;
    background: {style_cfg["card_bg"]};
    border: 1px solid {style_cfg["card_border"]};
    border-radius: 14px;
    padding: 14px 22px 16px 22px;
    box-shadow: 0 14px 36px rgba(0,0,0,0.55);
  }}
  .loc-top {{
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 6px;
  }}
  .loc-dot {{
    width: 11px;
    height: 11px;
    border-radius: 50%;
    background: {style_cfg["accent_alt"]};
    box-shadow: 0 0 12px {style_cfg["accent_alt"]};
  }}
  .loc-tag {{
    font-size: 22px;
    font-weight: 700;
    letter-spacing: 0.12em;
    text-transform: uppercase;
    color: {style_cfg["accent"]};
  }}
  .loc-title {{
    font-size: {34 if is_portrait else 30}px;
    font-weight: 800;
    color: {style_cfg["text_main"]};
    line-height: 1.25;
  }}
  .loc-sub {{
    font-size: 23px;
    color: {style_cfg["text_dim"]};
    margin-top: 4px;
  }}

  /* 2. CLUE CALLOUT (SVG LEADER LINE + TARGET RING) */
  .callout-svg {{
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    overflow: visible;
  }}
  .callout-card {{
    position: absolute;
    background: {style_cfg["card_bg"]};
    border: 1.5px solid {style_cfg["accent"]};
    border-radius: 12px;
    padding: 12px 18px;
    box-shadow: 0 12px 30px rgba(0,0,0,0.65);
    max-width: {int(width * 0.48)}px;
  }}
  .callout-card .c-tag {{
    font-size: 18px;
    font-weight: 800;
    letter-spacing: 0.1em;
    color: {style_cfg["accent"]};
    text-transform: uppercase;
  }}
  .callout-card .c-title {{
    font-size: 28px;
    font-weight: 800;
    color: {style_cfg["text_main"]};
    line-height: 1.25;
  }}
  .callout-card .c-sub {{
    font-size: 20px;
    color: {style_cfg["text_dim"]};
    margin-top: 2px;
  }}

  /* 3. KEYWORD POP */
  .kw-pop {{
    position: absolute;
    top: {int(height * 0.22)}px;
    left: 50%;
    transform: translateX(-50%);
    text-align: center;
    padding: 18px 34px;
    border-radius: 16px;
    background: {style_cfg["card_bg"]};
    border-top: 3px solid {style_cfg["accent"]};
    border-bottom: 3px solid {style_cfg["accent"]};
    box-shadow: 0 18px 44px rgba(0,0,0,0.7);
    max-width: {int(width * 0.84)}px;
  }}
  .kw-tag {{
    font-size: 20px;
    font-weight: 800;
    letter-spacing: 0.16em;
    color: {style_cfg["accent_alt"]};
    text-transform: uppercase;
    margin-bottom: 4px;
  }}
  .kw-title {{
    font-size: {56 if is_portrait else 52}px;
    font-weight: 900;
    color: {style_cfg["text_main"]};
    line-height: 1.2;
    text-shadow: 0 4px 16px rgba(0,0,0,0.85);
  }}

  /* 4. INFO / STEP CARD */
  .info-card {{
    position: absolute;
    top: {110 if is_portrait else 70}px;
    left: 50%;
    transform: translateX(-50%);
    width: {int(width * 0.84) if is_portrait else int(width * 0.44)}px;
    background: {style_cfg["card_bg"]};
    border: 1px solid {style_cfg["card_border"]};
    border-radius: 18px;
    padding: 20px 26px;
    box-shadow: 0 16px 40px rgba(0,0,0,0.65);
  }}
  .info-title {{
    font-size: 32px;
    font-weight: 800;
    color: {style_cfg["accent"]};
    margin-bottom: 12px;
    border-bottom: 1px solid rgba(255,255,255,0.12);
    padding-bottom: 8px;
  }}
  .info-item {{
    display: flex;
    align-items: flex-start;
    gap: 12px;
    font-size: 25px;
    font-weight: 600;
    color: {style_cfg["text_main"]};
    margin-bottom: 9px;
    line-height: 1.3;
  }}
  .info-num {{
    min-width: 30px;
    height: 30px;
    border-radius: 8px;
    background: {style_cfg["accent"]}28;
    border: 1px solid {style_cfg["accent"]};
    color: {style_cfg["accent"]};
    display: flex;
    align-items: center;
    justify-content: center;
    font-size: 18px;
    font-weight: 800;
  }}

  /* 5. CUSTOM SVG PANEL */
  .custom-svg-wrap {{
    position: absolute;
    top: {110 if is_portrait else 70}px;
    left: 50%;
    transform: translateX(-50%);
    width: {int(width * 0.84) if is_portrait else int(width * 0.50)}px;
    padding: 20px;
    border-radius: 18px;
    background: {style_cfg["card_bg"]};
    border: 1px solid {style_cfg["card_border"]};
    box-shadow: 0 16px 40px rgba(0,0,0,0.65);
  }}
  .custom-svg-title {{
    font-size: 26px;
    font-weight: 800;
    color: {style_cfg["accent"]};
    margin-bottom: 10px;
    text-align: center;
  }}
  .custom-svg-box svg {{
    width: 100%;
    height: auto;
    display: block;
  }}
</style>
</head>
<body>
  <div id="stage">
    <div id="gfx-layer"></div>
    <div id="caption-wrap"><div id="caption-box"></div></div>
  </div>

<script>
const DATA = {payload_json};
const W = DATA.width;
const H = DATA.height;
const ACCENT = DATA.style.accent;
const ACCENT_ALT = DATA.style.accent_alt;

const captionBox = document.getElementById("caption-box");
const gfxLayer = document.getElementById("gfx-layer");

let activeCapIdx = -1;
let activeGfxIdx = -1;
let activeSvgStrokes = [];

function clamp(v, a, b) {{ return Math.max(a, Math.min(b, v)); }}
function easeOutCubic(x) {{ return 1 - Math.pow(1 - clamp(x, 0, 1), 3); }}
function easeOutBack(x) {{
  const t = clamp(x, 0, 1);
  const c1 = 1.70158, c3 = c1 + 1;
  return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
}}
function esc(s) {{
  return String(s || "").replace(/[&<>"']/g, m => ({{
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }}[m]));
}}

function findActiveIdx(arr, t) {{
  for (let i = 0; i < arr.length; i++) {{
    if (t >= arr[i].start && t <= arr[i].end) return i;
  }}
  return -1;
}}

function renderCaption(t) {{
  const idx = findActiveIdx(DATA.captions, t);
  if (idx === -1) {{
    if (activeCapIdx !== -1) {{
      captionBox.style.opacity = "0";
      captionBox.innerHTML = "";
      activeCapIdx = -1;
    }}
    return;
  }}

  const chunk = DATA.captions[idx];
  if (idx !== activeCapIdx) {{
    activeCapIdx = idx;
    captionBox.innerHTML = chunk.words.map((w, wi) =>
      `<span class="cap-word" data-wi="${{wi}}">${{esc(w.word)}}</span>`
    ).join("");
  }}

  const enterP = easeOutCubic((t - chunk.start) / 0.14);
  const exitP = chunk.end - t < 0.12 ? clamp((chunk.end - t) / 0.12, 0, 1) : 1;
  captionBox.style.opacity = (enterP * exitP).toFixed(3);
  captionBox.style.transform = `translateY(${{((1 - enterP) * 14).toFixed(1)}}px) scale(${{(0.95 + 0.05 * enterP).toFixed(3)}})`;

  const spans = captionBox.children;
  for (let i = 0; i < chunk.words.length; i++) {{
    const w = chunk.words[i];
    const sp = spans[i];
    if (!sp) continue;
    if (t >= w.start_s && t <= w.end_s + 0.04) {{
      const wp = easeOutBack((t - w.start_s) / 0.12);
      sp.className = "cap-word active";
      sp.style.transform = `scale(${{(1 + 0.10 * wp).toFixed(3)}}) translateY(${{(-3 * wp).toFixed(1)}}px)`;
    }} else if (t > w.end_s) {{
      sp.className = "cap-word spoken";
      sp.style.transform = "scale(1)";
    }} else {{
      sp.className = "cap-word";
      sp.style.transform = "scale(1)";
    }}
  }}
}}

function mountGraphic(g) {{
  activeSvgStrokes = [];
  if (g.type === "location_badge") {{
    gfxLayer.innerHTML = `
      <div class="loc-badge" id="g-card">
        <div class="loc-top">
          <div class="loc-dot" id="g-dot"></div>
          <div class="loc-tag">${{esc(g.badge_tag || "SCENE")}}</div>
        </div>
        <div class="loc-title">${{esc(g.title)}}</div>
        ${{g.subtitle ? `<div class="loc-sub">${{esc(g.subtitle)}}</div>` : ""}}
        <svg width="100%" height="6" style="margin-top:10px;display:block;">
          <line id="g-line" x1="0" y1="3" x2="1000" y2="3" stroke="${{ACCENT}}" stroke-width="3" stroke-linecap="round" />
        </svg>
      </div>`;
    const ln = document.getElementById("g-line");
    if (ln) {{
      ln.style.strokeDasharray = "1000";
      activeSvgStrokes.push({{ el: ln, len: 1000, delay: 0.12, dur: 0.55 }});
    }}
  }} else if (g.type === "clue_callout") {{
    const tx = Math.round(g.target_x * W);
    const ty = Math.round(g.target_y * H);
    const goRight = g.target_x < 0.52;
    const elbowX = tx + (goRight ? 95 : -95);
    const elbowY = Math.max(120, ty - 115);
    const endX = elbowX + (goRight ? 110 : -110);
    const cardLeft = goRight ? endX + 8 : Math.max(24, endX - Math.round(W * 0.44));
    const cardTop = Math.max(70, elbowY - 42);
    const pathD = `M ${{tx}} ${{ty}} L ${{elbowX}} ${{elbowY}} L ${{endX}} ${{elbowY}}`;

    gfxLayer.innerHTML = `
      <svg class="callout-svg" viewBox="0 0 ${{W}} ${{H}}">
        <circle id="g-ring1" cx="${{tx}}" cy="${{ty}}" r="26" fill="none" stroke="${{ACCENT}}" stroke-width="3.5" />
        <circle id="g-ring2" cx="${{tx}}" cy="${{ty}}" r="44" fill="none" stroke="${{ACCENT_ALT}}" stroke-width="2" stroke-dasharray="10 8" />
        <circle cx="${{tx}}" cy="${{ty}}" r="6" fill="${{ACCENT}}" />
        <path id="g-leader" d="${{pathD}}" fill="none" stroke="${{ACCENT}}" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
      <div class="callout-card" id="g-card" style="left:${{cardLeft}}px; top:${{cardTop}}px;">
        ${{g.badge_tag ? `<div class="c-tag">${{esc(g.badge_tag)}}</div>` : ""}}
        <div class="c-title">${{esc(g.title)}}</div>
        ${{g.subtitle ? `<div class="c-sub">${{esc(g.subtitle)}}</div>` : ""}}
      </div>`;
    const leader = document.getElementById("g-leader");
    if (leader && leader.getTotalLength) {{
      const L = leader.getTotalLength();
      leader.style.strokeDasharray = L;
      activeSvgStrokes.push({{ el: leader, len: L, delay: 0.08, dur: 0.42 }});
    }}
  }} else if (g.type === "keyword_pop") {{
    gfxLayer.innerHTML = `
      <div class="kw-pop" id="g-card">
        ${{g.badge_tag ? `<div class="kw-tag">${{esc(g.badge_tag)}}</div>` : ""}}
        <div class="kw-title">${{esc(g.title)}}</div>
      </div>`;
  }} else if (g.type === "info_card") {{
    const items = (g.items && g.items.length) ? g.items : (g.subtitle ? [g.subtitle] : []);
    gfxLayer.innerHTML = `
      <div class="info-card" id="g-card">
        <div class="info-title">${{esc(g.title || g.badge_tag || "KEY POINTS")}}</div>
        ${{items.map((it, idx) => `
          <div class="info-item" id="g-item-${{idx}}">
            <div class="info-num">${{idx + 1}}</div>
            <div>${{esc(it)}}</div>
          </div>`).join("")}}
      </div>`;
  }} else if (g.type === "custom_svg") {{
    gfxLayer.innerHTML = `
      <div class="custom-svg-wrap" id="g-card">
        ${{g.title ? `<div class="custom-svg-title">${{esc(g.title)}}</div>` : ""}}
        <div class="custom-svg-box">${{g.svg_markup || ""}}</div>
      </div>`;
    gfxLayer.querySelectorAll("path, line, polyline, circle, rect").forEach((el, idx) => {{
      try {{
        if (el.getTotalLength) {{
          const L = el.getTotalLength();
          if (L > 0) {{
            el.style.strokeDasharray = L;
            activeSvgStrokes.push({{ el, len: L, delay: 0.1 + idx * 0.08, dur: 0.55 }});
          }}
        }}
      }} catch (e) {{}}
    }});
  }}
}}

function renderGraphic(t) {{
  const idx = findActiveIdx(DATA.graphics, t);
  if (idx === -1) {{
    if (activeGfxIdx !== -1) {{
      gfxLayer.innerHTML = "";
      activeGfxIdx = -1;
      activeSvgStrokes = [];
    }}
    return;
  }}
  const g = DATA.graphics[idx];
  if (idx !== activeGfxIdx) {{
    activeGfxIdx = idx;
    mountGraphic(g);
  }}

  const localT = t - g.start;
  const remT = g.end - t;
  const inP = easeOutCubic(localT / 0.28);
  const outP = remT < 0.24 ? clamp(remT / 0.24, 0, 1) : 1;
  const alpha = (inP * outP).toFixed(3);

  gfxLayer.style.opacity = alpha;

  const card = document.getElementById("g-card");
  if (card) {{
    if (g.type === "keyword_pop") {{
      const pop = easeOutBack(localT / 0.26);
      card.style.transform = `translateX(-50%) scale(${{(0.75 + 0.25 * pop).toFixed(3)}})`;
    }} else if (g.type === "location_badge") {{
      card.style.transform = `translateX(${{((-34) * (1 - inP)).toFixed(1)}}px)`;
    }} else if (g.type === "info_card" || g.type === "custom_svg") {{
      card.style.transform = `translateX(-50%) translateY(${{((1 - inP) * 20).toFixed(1)}}px)`;
    }} else if (g.type === "clue_callout") {{
      const cardIn = easeOutCubic((localT - 0.24) / 0.24);
      card.style.opacity = cardIn.toFixed(3);
      card.style.transform = `translateY(${{((1 - cardIn) * 12).toFixed(1)}}px)`;
    }}
  }}

  const dot = document.getElementById("g-dot");
  if (dot) {{
    const pulse = 0.65 + 0.35 * Math.sin(localT * 6.5);
    dot.style.opacity = pulse.toFixed(3);
  }}

  const ring1 = document.getElementById("g-ring1");
  const ring2 = document.getElementById("g-ring2");
  if (ring1) {{
    const s = 0.92 + 0.14 * (0.5 + 0.5 * Math.sin(localT * 5.0));
    ring1.setAttribute("r", (26 * s).toFixed(1));
  }}
  if (ring2) {{
    const deg = (localT * 45) % 360;
    const cx = ring2.getAttribute("cx"), cy = ring2.getAttribute("cy");
    ring2.setAttribute("transform", `rotate(${{deg.toFixed(1)}} ${{cx}} ${{cy}})`);
  }}

  for (const st of activeSvgStrokes) {{
    const p = easeOutCubic((localT - st.delay) / st.dur);
    st.el.style.strokeDashoffset = (st.len * (1 - p)).toFixed(2);
  }}

  if (g.type === "info_card" && g.items) {{
    for (let i = 0; i < g.items.length; i++) {{
      const itemEl = document.getElementById(`g-item-${{i}}`);
      if (itemEl) {{
        const ip = easeOutCubic((localT - (0.14 + i * 0.14)) / 0.22);
        itemEl.style.opacity = ip.toFixed(3);
        itemEl.style.transform = `translateX(${{((1 - ip) * 18).toFixed(1)}}px)`;
      }}
    }}
  }}
}}

window.__seek = function(t) {{
  renderGraphic(t);
  renderCaption(t);
}};
window.__seek(0);
</script>
</body>
</html>
"""


def render_playwright_overlay_video(
    output_mov_path,
    width,
    height,
    fps,
    total_frames,
    style_cfg,
    caption_chunks,
    graphic_events,
    sub_bottom_margin,
    temp_dir,
):
    if sync_playwright is None:
        raise RuntimeError("Playwright is not installed. Run: pip install playwright && playwright install chromium")

    temp_dir = Path(temp_dir)
    html_path = temp_dir / "overlay_scene.html"
    html_content = _build_overlay_html(
        width=width,
        height=height,
        style_cfg=style_cfg,
        caption_chunks=caption_chunks,
        graphic_events=graphic_events,
        sub_bottom_margin=sub_bottom_margin,
    )
    html_path.write_text(html_content, encoding="utf-8")

    # Build quick lookup of active frame intervals so silent/static gaps reuse the prior PNG frame
    active_ranges = []
    for c in caption_chunks:
        active_ranges.append((max(0.0, c["start"] - 0.05), c["end"] + 0.08))
    for g in graphic_events:
        active_ranges.append((max(0.0, g["start"] - 0.05), g["end"] + 0.08))

    def is_frame_active(t_sec):
        for st, et in active_ranges:
            if st <= t_sec <= et:
                return True
        return False

    log_path = temp_dir / "overlay_ffmpeg.log"
    ffmpeg_cmd = [
        "ffmpeg", "-y",
        "-f", "image2pipe",
        "-vcodec", "png",
        "-framerate", str(fps),
        "-i", "-",
        "-an",
        "-frames:v", str(total_frames),
        "-c:v", "png",
        "-pix_fmt", "rgba",
        str(output_mov_path),
    ]

    print(f"Rendering HTML/SVG motion overlay ({total_frames} frames @ {fps}fps via Chromium)...")
    with open(log_path, "w", encoding="utf-8") as log_f:
        proc = subprocess.Popen(
            ffmpeg_cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=log_f,
            bufsize=10 * 1024 * 1024,
        )

        blank_png = None
        last_was_blank = False

        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page(
                    viewport={"width": width, "height": height},
                    device_scale_factor=1,
                )
                page.goto(html_path.resolve().as_uri(), wait_until="load")

                # Capture one truly blank transparent PNG at t = -1.0 to reuse across empty intervals
                page.evaluate("window.__seek(-1.0)")
                blank_png = page.screenshot(omit_background=True, type="png")

                step_report = max(1, total_frames // 10)
                for f_idx in range(total_frames):
                    t_sec = f_idx / float(fps)
                    if is_frame_active(t_sec):
                        page.evaluate(f"window.__seek({t_sec:.4f})")
                        png_bytes = page.screenshot(omit_background=True, type="png")
                        proc.stdin.write(png_bytes)
                        last_was_blank = False
                    else:
                        if not last_was_blank:
                            page.evaluate("window.__seek(-1.0)")
                        proc.stdin.write(blank_png)
                        last_was_blank = True

                    if (f_idx + 1) % step_report == 0 or f_idx == total_frames - 1:
                        pct = int(round(((f_idx + 1) / total_frames) * 100))
                        print(f"   Overlay progress: {pct}% ({f_idx + 1}/{total_frames} frames)")

                browser.close()
        finally:
            if proc.stdin:
                proc.stdin.close()
            ret = proc.wait()
            if ret != 0:
                err_tail = log_path.read_text(encoding="utf-8", errors="replace")[-2500:]
                raise RuntimeError(f"Overlay FFmpeg failed:\n{err_tail}")

    return Path(output_mov_path)