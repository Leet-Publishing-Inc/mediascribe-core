"""Deterministic, zero-API-key structural digest: chapters, key takeaways, timestamped quotes, action items, Markdown."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from mediascribe.transcripts import format_mmss

_STOPWORDS = frozenset(
    {
        "the", "and", "that", "this", "with", "for", "are", "was", "were", "have", "has", "had",
        "not", "but", "you", "your", "they", "their", "them", "from", "into", "about", "what",
        "when", "where", "which", "who", "how", "why", "will", "would", "could", "should", "can",
        "just", "like", "know", "really", "think", "going", "actually", "kind", "sort", "thing",
        "things", "very", "more", "most", "some", "there", "here", "then", "than", "also", "been",
        "being", "over", "only", "much", "many", "make", "made", "want", "need", "well", "right",
        "yeah", "okay", "sure", "mean", "because", "through", "something", "someone", "people",
        "time", "work", "good", "great", "little", "even", "still", "back", "other", "first",
        "one", "two", "three", "out", "our", "all", "any", "its", "it's", "we're", "don't",
        "that's", "you're", "they're", "i'm", "can't", "won't", "didn't", "doesn't", "isn't",
        "stuff", "now", "get", "got", "gets", "getting", "say", "said", "says", "see", "let",
        "way", "use", "used", "using", "yes", "yeah", "nope", "basically", "pretty", "maybe",
        "probably", "lot", "lots", "bit", "kind", "put", "take", "come", "look", "give", "try",
        "doing", "done", "did", "does", "had", "has", "have", "been", "being", "who", "whom",
    }
)

_TOKEN_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9_-]{2,}")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

_ACTION_PATTERNS = (
    re.compile(r"\b(we should|you should|make sure to|be sure to|start by|try to|need to|recommend|action item|next step|don't forget to|always check|measure|ship|automate|audit|test)\b", re.IGNORECASE),
)

_INSIGHT_PATTERNS = (
    re.compile(r"\b(the key|the takeaway|the lesson|important|biggest mistake|surprising|actually|turns out|in practice|the reason|what works|benchmark|percent|%|\$\d+)\b", re.IGNORECASE),
)


def _tokenize(text: str) -> list[str]:
    return [tok.lower() for tok in _TOKEN_RE.findall(text) if tok.lower() not in _STOPWORDS]


def _normalize_input_segments(
    segments: list[dict[str, Any]] | None,
    text: str | None,
) -> list[dict[str, Any]]:
    if segments:
        cleaned: list[dict[str, Any]] = []
        for seg in segments:
            seg_text = str(seg.get("text", "") or "").strip()
            if not seg_text:
                continue
            start = float(seg.get("start", 0.0) or 0.0)
            end = float(seg.get("end", start) or start)
            cleaned.append({"start": round(start, 3), "end": round(max(end, start), 3), "text": seg_text})
        if cleaned:
            return cleaned

    if text and text.strip():
        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text.strip()) if s.strip()]
        cursor = 0.0
        synth: list[dict[str, Any]] = []
        for sent in sentences:
            dur = round(max(1.5, len(sent.split()) / 2.5), 2)
            synth.append({"start": round(cursor, 2), "end": round(cursor + dur, 2), "text": sent})
            cursor += dur
        return synth

    return []


def _cosine_similarity(c1: Counter[str], c2: Counter[str]) -> float:
    if not c1 or not c2:
        return 0.0
    common = set(c1.keys()) & set(c2.keys())
    dot = sum(c1[k] * c2[k] for k in common)
    mag1 = math.sqrt(sum(v * v for v in c1.values()))
    mag2 = math.sqrt(sum(v * v for v in c2.values()))
    if mag1 == 0.0 or mag2 == 0.0:
        return 0.0
    return dot / (mag1 * mag2)


def _label_chapter(segs: list[dict[str, Any]], global_tf: Counter[str], chapter_idx: int) -> str:
    local_counts: Counter[str] = Counter()
    for seg in segs:
        local_counts.update(_tokenize(seg["text"]))
    if not local_counts:
        return f"Part {chapter_idx}"
    # Score keywords by local frequency boosted by distinctiveness vs global corpus
    scored = []
    total_global = max(1, sum(global_tf.values()))
    for word, count in local_counts.items():
        idf = math.log(1.0 + total_global / (1.0 + global_tf[word]))
        scored.append((count * idf, word))
    scored.sort(reverse=True)
    top_words = [w.replace("_", " ").title() for _, w in scored[:3]]
    return " & ".join(top_words[:2]) if len(top_words) >= 2 else top_words[0]


def _pick_summary_sentence(segs: list[dict[str, Any]], global_tf: Counter[str]) -> str:
    best_score = -1.0
    best_text = segs[0]["text"]
    for seg in segs:
        text = seg["text"].strip()
        words = _tokenize(text)
        if len(text) < 25:
            continue
        score = sum(min(global_tf[w], 5) for w in set(words)) / max(1.0, math.sqrt(len(words) + 1))
        if any(p.search(text) for p in _INSIGHT_PATTERNS):
            score *= 1.4
        if score > best_score:
            best_score = score
            best_text = text
    return best_text


def extract_chapters_and_actions(
    *,
    segments: list[dict[str, Any]] | None = None,
    text: str | None = None,
    title: str = "Transcript Digest",
    max_chapters: int = 8,
) -> dict[str, Any]:
    """Build deterministic topic chapters, takeaways, timestamped quotes, action items, and Markdown show notes."""
    norm_segments = _normalize_input_segments(segments, text)
    if not norm_segments:
        return {
            "title": title,
            "durationSec": 0.0,
            "wordCount": 0,
            "topKeywords": [],
            "chapters": [],
            "keyTakeaways": [],
            "notableQuotes": [],
            "actionItems": [],
            "markdown": f"# {title}\n\n*No transcript content available.*\n",
        }

    global_tf: Counter[str] = Counter()
    total_words = 0
    for seg in norm_segments:
        total_words += len(seg["text"].split())
        global_tf.update(_tokenize(seg["text"]))

    duration_sec = round(max(seg["end"] for seg in norm_segments), 3)
    target_chapters = max(1, min(int(max_chapters), len(norm_segments), 15))
    # Cap chapters proportionally for short clips
    if len(norm_segments) < 4:
        target_chapters = 1
    elif target_chapters > max(1, len(norm_segments) // 2):
        target_chapters = max(1, len(norm_segments) // 2)

    # Detect boundaries in O(N) using pre-tokenized segments + sliding window lexical shift + silence gaps
    seg_counters = [Counter(_tokenize(seg["text"])) for seg in norm_segments]
    boundary_scores: list[tuple[float, int]] = []
    window = max(2, min(40, len(norm_segments) // max(target_chapters * 2, 4)))

    left_tokens: Counter[str] = Counter()
    right_tokens: Counter[str] = Counter()
    for seg_c in seg_counters[0:1]:
        left_tokens.update(seg_c)
    for seg_c in seg_counters[1 : min(len(norm_segments), 1 + window)]:
        right_tokens.update(seg_c)

    for i in range(1, len(norm_segments)):
        if i > 1:
            # Slide i-1 from right window into left window
            prev_c = seg_counters[i - 1]
            left_tokens.update(prev_c)
            right_tokens.subtract(prev_c)
            # Evict segment falling off the left edge
            evict_left = i - 1 - window
            if evict_left >= 0:
                left_tokens.subtract(seg_counters[evict_left])
            # Add segment entering the right edge
            enter_right = i - 1 + window
            if enter_right < len(norm_segments):
                right_tokens.update(seg_counters[enter_right])
            # Periodically prune zero counts
            if i % 64 == 0:
                left_tokens += Counter()
                right_tokens += Counter()

        gap = max(0.0, norm_segments[i]["start"] - norm_segments[i - 1]["end"])
        lexical_shift = 1.0 - _cosine_similarity(left_tokens, right_tokens)
        score = lexical_shift + min(gap / 4.0, 1.5)
        boundary_scores.append((score, i))

    min_gap_indices = max(1, len(norm_segments) // (target_chapters + 1))
    chosen_splits: list[int] = []
    for _score, idx in sorted(boundary_scores, reverse=True):
        if len(chosen_splits) >= target_chapters - 1:
            break
        if all(abs(idx - existing) >= min_gap_indices for existing in chosen_splits):
            chosen_splits.append(idx)
    chosen_splits.sort()

    split_points = [0, *chosen_splits, len(norm_segments)]
    chapters: list[dict[str, Any]] = []
    for c_idx in range(len(split_points) - 1):
        chunk = norm_segments[split_points[c_idx] : split_points[c_idx + 1]]
        if not chunk:
            continue
        chapters.append(
            {
                "index": len(chapters) + 1,
                "start": chunk[0]["start"],
                "end": chunk[-1]["end"],
                "timestamp": format_mmss(chunk[0]["start"]),
                "title": _label_chapter(chunk, global_tf, len(chapters) + 1),
                "summary": _pick_summary_sentence(chunk, global_tf),
                "segmentCount": len(chunk),
            }
        )

    # Extract action items
    action_items: list[dict[str, Any]] = []
    seen_actions: set[str] = set()
    for seg in norm_segments:
        txt = seg["text"].strip()
        if len(txt) < 20 or len(txt) > 320:
            continue
        if any(p.search(txt) for p in _ACTION_PATTERNS):
            norm_key = txt.lower()[:80]
            if norm_key not in seen_actions:
                seen_actions.add(norm_key)
                action_items.append(
                    {
                        "timestamp": format_mmss(seg["start"]),
                        "start": seg["start"],
                        "text": txt,
                    }
                )
        if len(action_items) >= 8:
            break

    # Extract notable timestamped quotes (dense informative statements)
    quote_candidates: list[tuple[float, dict[str, Any]]] = []
    for seg in norm_segments:
        txt = seg["text"].strip()
        if not (45 <= len(txt) <= 260):
            continue
        toks = _tokenize(txt)
        if len(toks) < 5:
            continue
        score = sum(min(global_tf[t], 4) for t in set(toks)) / math.sqrt(len(toks))
        if any(p.search(txt) for p in _INSIGHT_PATTERNS):
            score *= 1.5
        quote_candidates.append((score, seg))
    quote_candidates.sort(key=lambda pair: pair[0], reverse=True)

    notable_quotes: list[dict[str, Any]] = []
    used_starts: list[float] = []
    for _score, seg in quote_candidates:
        if len(notable_quotes) >= 5:
            break
        if any(abs(seg["start"] - s) < 20.0 for s in used_starts):
            continue
        used_starts.append(seg["start"])
        notable_quotes.append(
            {
                "timestamp": format_mmss(seg["start"]),
                "start": seg["start"],
                "quote": seg["text"].strip(),
            }
        )
    notable_quotes.sort(key=lambda q: q["start"])

    key_takeaways = [f"[{ch['timestamp']}] {ch['title']}: {ch['summary']}" for ch in chapters[:5]]
    top_keywords = [word for word, _count in global_tf.most_common(10)]

    # Render clean Markdown show notes
    md_lines = [
        f"# {title}",
        "",
        f"- **Duration:** {format_mmss(duration_sec)} ({duration_sec:.1f}s)",
        f"- **Words:** {total_words}",
        f"- **Top Topics:** {', '.join(top_keywords) if top_keywords else 'n/a'}",
        "",
        "## Chapters",
    ]
    for ch in chapters:
        md_lines.append(f"- **[{ch['timestamp']}] {ch['title']}** — {ch['summary']}")

    if notable_quotes:
        md_lines.extend(["", "## Notable Quotes"])
        for q in notable_quotes:
            md_lines.append(f"> \"{q['quote']}\" — `[{q['timestamp']}]`")

    if action_items:
        md_lines.extend(["", "## Action Items"])
        for act in action_items:
            md_lines.append(f"- [ ] `[{act['timestamp']}]` {act['text']}")

    md_lines.append("")
    markdown = "\n".join(md_lines)

    return {
        "title": title,
        "durationSec": duration_sec,
        "wordCount": total_words,
        "topKeywords": top_keywords,
        "chapters": chapters,
        "keyTakeaways": key_takeaways,
        "notableQuotes": notable_quotes,
        "actionItems": action_items,
        "markdown": markdown,
    }
