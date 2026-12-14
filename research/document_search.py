"""Bounded keyword retrieval with original character offsets (not semantic search)."""
import re


def keyword_matches(documents, query, context_chars, *, seen=()):
    """documents: iterable of (physical page or None, original text).

    Rank short overlapping windows by distinct query terms, then phrase match,
    then whether a previously delivered section already contains the window.
    Never rewrite source text or its offsets.
    """
    terms = list({word.casefold(): word for word in re.findall(r'[^\W_]+', query)}.values())[:12]
    if not terms:
        return []
    pattern = re.compile(r'(?<!\w)(?:' + '|'.join(re.escape(t) for t in sorted(terms, key=len, reverse=True)) + r')(?!\w)', re.IGNORECASE)
    phrase = re.compile(r'\s+'.join(re.escape(t) for t in terms), re.IGNORECASE)
    normalized_terms = {term.casefold() for term in terms}
    longest = max(map(len, terms))
    candidates = []
    seen_by_page = {}
    for section in seen:
        seen_by_page.setdefault(section.page, []).append((section.start, section.end))
    for page, text in documents:
        for base in range(0, len(text), context_chars):
            # Anchor in a disjoint core, then score the surrounding original text.
            # Slice with one character of overlap so word boundaries are correct.
            core_end = min(len(text), base + context_chars)
            anchor = next((m for m in pattern.finditer(text, max(0, base-1), min(len(text),core_end+longest+1))
                           if base <= m.start() < core_end), None)
            if anchor is None:
                continue
            start = max(0, anchor.start() - context_chars)
            end = min(len(text), anchor.end() + context_chars)
            snippet = text[start:end]
            matched = {m.group().casefold() for m in pattern.finditer(snippet)}
            matched.intersection_update(normalized_terms)
            if not matched:
                continue
            covered = any(a <= start and b >= end for a,b in seen_by_page.get(page, ()))
            rank = (len(matched), bool(phrase.search(snippet)), not covered)
            candidates.append((rank,page,start,end,anchor.start(),sorted(matched)))
    candidates.sort(key=lambda hit: hit[0], reverse=True)
    selected = []
    for _,page,start,end,offset,matched in candidates:
        if any(page == item['page'] and min(end,item['end'])-max(start,item['start']) >= .5*min(end-start,item['end']-item['start']) for item in selected):
            continue
        selected.append({'page':page,'start':start,'end':end,'match_start':offset,'matched_terms':matched})
        if len(selected)==3:
            break
    return selected
