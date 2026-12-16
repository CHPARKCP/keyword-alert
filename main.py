# -*- coding: utf-8 -*-
"""
키워드 기사 알림 (ntfy)

동작 순서
1. 키워드별로 Google 뉴스(RSS)와 네이버 뉴스(API, 선택)를 검색한다.
2. 이미 알림을 보낸 기사인지 seen.json 과 비교한다.
3. 새 기사만 ntfy 로 휴대폰에 알림을 보낸다.

설정값은 모두 GitHub Secrets 에서 읽는다(코드를 고칠 필요 없음).
- NTFY_TOPIC          : ntfy 주제 이름 (필수)
- KEYWORDS            : 감시할 키워드, 쉼표로 구분 (필수)  예) 이촌회계법인,K-IFRS 1118
- NAVER_CLIENT_ID     : 네이버 검색 API 아이디 (선택)
- NAVER_CLIENT_SECRET : 네이버 검색 API 비밀번호 (선택)

외부 라이브러리를 쓰지 않으므로 별도 설치가 필요 없다.
"""

import hashlib
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

SEEN_FILE = "seen.json"
MAX_SEEN = 5000            # 기억해 둘 기사 수 (오래된 것부터 지움)
MAX_ALERTS_PER_RUN = 10    # 한 번 실행에 보낼 개별 알림 최대 개수
TIMEOUT = 20


def env(name, required=False):
    value = os.environ.get(name, "").strip()
    if required and not value:
        print(f"[오류] GitHub Secrets 에 {name} 값이 없습니다.")
        sys.exit(1)
    return value


def fetch(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    req.add_header("User-Agent", "Mozilla/5.0 (keyword-alert)")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read()


def clean(text):
    """HTML 태그와 특수문자 코드를 없앤다."""
    text = re.sub(r"<[^>]+>", "", text or "")
    return html.unescape(text).strip()


def make_id(title, link):
    """기사 식별값. 제목 기준으로 만들어 같은 기사의 중복 알림을 줄인다."""
    base = re.sub(r"\s+", "", clean(title))[:60] or link
    return hashlib.sha256(base.encode("utf-8")).hexdigest()[:16]


def search_google(keyword):
    q = urllib.parse.quote(f'"{keyword}" when:1d')
    url = f"https://news.google.com/rss/search?q={q}&hl=ko&gl=KR&ceid=KR:ko"
    root = ET.fromstring(fetch(url))
    items = []
    for it in root.iter("item"):
        title = clean(it.findtext("title"))
        link = (it.findtext("link") or "").strip()
        source = clean(it.findtext("source")) or "Google 뉴스"
        # Google 제목 끝의 " - 언론사명" 을 떼어 네이버 결과와 중복 판정을 맞춘다.
        if source and title.endswith(" - " + source):
            title = title[: -len(" - " + source)]
        if title and link:
            items.append({"title": title, "link": link, "source": source})
    return items


def search_naver(keyword, cid, secret):
    q = urllib.parse.quote(keyword)
    url = f"https://openapi.naver.com/v1/search/news.json?query={q}&display=30&sort=date"
    data = json.loads(fetch(url, {
        "X-Naver-Client-Id": cid,
        "X-Naver-Client-Secret": secret,
    }))
    items = []
    for it in data.get("items", []):
        title = clean(it.get("title"))
        link = it.get("originallink") or it.get("link") or ""
        if title and link:
            items.append({"title": title, "link": link, "source": "네이버 뉴스"})
    return items


def send_ntfy(topic, title, message, click=None, priority=4):
    payload = {
        "topic": topic,
        "title": title,
        "message": message,
        "priority": priority,
    }
    if click:
        payload["click"] = click
    req = urllib.request.Request(
        "https://ntfy.sh/",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        resp.read()


def load_seen():
    if not os.path.exists(SEEN_FILE):
        return None  # 첫 실행
    with open(SEEN_FILE, encoding="utf-8") as f:
        return json.load(f)


def save_seen(seen):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(seen[-MAX_SEEN:], f)


def main():
    topic = env("NTFY_TOPIC", required=True)
    keywords = [k.strip() for k in env("KEYWORDS", required=True).split(",") if k.strip()]
    naver_id = env("NAVER_CLIENT_ID")
    naver_secret = env("NAVER_CLIENT_SECRET")

    seen = load_seen()
    first_run = seen is None
    seen = seen or []
    seen_set = set(seen)

    new_items = []
    for kw in keywords:
        results = []
        try:
            results += search_google(kw)
        except Exception as e:
            print(f"[경고] Google 뉴스 검색 실패 ({kw}): {e}")
        if naver_id and naver_secret:
            try:
                results += search_naver(kw, naver_id, naver_secret)
            except Exception as e:
                print(f"[경고] 네이버 뉴스 검색 실패 ({kw}): {e}")

        for item in results:
            item_id = make_id(item["title"], item["link"])
            if item_id in seen_set:
                continue
            seen_set.add(item_id)
            seen.append(item_id)
            item["keyword"] = kw
            new_items.append(item)

    print(f"키워드 {len(keywords)}개, 새 기사 {len(new_items)}건")

    if first_run:
        # 처음에는 기존 기사를 '이미 본 것'으로 기록만 하고 알림 폭탄을 막는다.
        send_ntfy(topic, "키워드 알림 설정 완료",
                  f"감시 키워드 {len(keywords)}개. 지금부터 새 기사가 나오면 알려드립니다.",
                  priority=3)
        save_seen(seen)
        return

    for item in new_items[:MAX_ALERTS_PER_RUN]:
        try:
            send_ntfy(topic,
                      f"[{item['keyword']}] 새 기사",
                      f"{item['title']}\n({item['source']})",
                      click=item["link"])
        except Exception as e:
            print(f"[경고] 알림 발송 실패: {e}")

    rest = len(new_items) - MAX_ALERTS_PER_RUN
    if rest > 0:
        send_ntfy(topic, "새 기사 추가 알림",
                  f"그 외 {rest}건이 더 있습니다. 뉴스에서 키워드로 검색해 보세요.",
                  priority=3)

    save_seen(seen)


if __name__ == "__main__":
    main()
