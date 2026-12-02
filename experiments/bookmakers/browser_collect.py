"""Collect public prematch league pages using one visible Chromium tab."""
import argparse
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from urllib.parse import urlsplit

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import TimeoutError as BrowserTimeout, sync_playwright

ROOT = Path(__file__).resolve().parent
ROW_SELECTORS = {
    "olimpbet.kz": 'tr[data-testid^="line-events-event-row-"]',
    "1xbet.kz": "main li.dashboard-game",
    "winline.kz": 'a.competitor-names[href*="/match/"]',
}
EXTRACT = r"""(elements, host) => elements.map(el => {
    const text = (node, selector) => node.querySelector(selector)?.innerText.trim() ?? null;
    if (host === 'olimpbet.kz') {
        const link = el.querySelector('a[data-testid^="line-events-event-competitors-"]');
        return {url: link?.href, cells: [...el.cells].map(cell => cell.innerText.trim())};
    }
    if (host === '1xbet.kz') {
        return {
            url: el.querySelector('a.dashboard-game-block__link')?.href,
            teams: [...el.querySelectorAll('.dashboard-game-team-info__name')].map(n => n.innerText.trim()),
            date: text(el,'.dashboard-game-info__date'), time: text(el,'.dashboard-game-info__time'),
            odds: [...el.querySelectorAll('.dashboard-markets__market')].map(n => text(n,'.ui-market__value')),
        };
    }
    const match = el.closest('.event-item');
    if (!match) return {};
    const group = el.closest('.events-group-tournament,.sport-container__tournament');
    const kickoff = match.innerText.split('\n').find(t => /^(?:(?:Сегодня|Завтра) |\d{1,2} [а-я]+ )\d{2}:\d{2}$/i.test(t));
    if (!kickoff || !group) return {};
    return {url: el.href, names: el.innerText.split('\n'), time: kickoff,
        country: text(group,'[data-t="title-category"]'), league: text(group,'[data-t="title-tournament"]'),
        odds: [...match.querySelectorAll('.outcome-button__odds')].map(x => x.innerText.trim())};
}).filter(row => row.url)"""


def collect(page, url, timeout, pause, result):
    host = urlsplit(url).hostname
    started = monotonic()
    denied = []

    def save_visible_winline_rows():
        # Read the current document once, without waiting, scrolling or navigating.
        if urlsplit(page.url)._replace(query="", fragment="").geturl().rstrip("/") != url.rstrip("/"):
            return
        try:
            visible = page.locator(ROW_SELECTORS[host]).filter(visible=True).evaluate_all(EXTRACT, host)
        except BrowserError:
            return
        found = {row["url"]: row for row in result.get("rows", [])}
        for row in visible:
            if row["url"].startswith(url.rstrip("/") + "/"):
                found[row["url"]] = row
        if found:
            result.setdefault("at", datetime.now(timezone.utc).isoformat())
            result["rows"] = list(found.values())

    def record_denial(detail):
        denied.append(detail["status"])
        if "access_response" not in result or detail["status"] == 429:
            result["access_response"] = detail

    def check_response(response):
        if urlsplit(response.url).hostname == host and response.status in (403, 429):
            detail = {
                "status": response.status, "path": urlsplit(response.url).path,
                "resource_type": response.request.resource_type,
                "method": response.request.method,
            }
            # Background HTTP errors alone do not establish whether the public
            # document is accessible. Record them without replaying requests.
            if (host == "winline.kz" and response.status == 403
                    and detail["resource_type"] in ("fetch", "xhr")):
                result.setdefault("background_warnings", []).append(detail)
                logging.warning("Winline background HTTP 403: %s", detail)
            else:
                record_denial(detail)

    def check_access():
        if 429 in denied:
            raise PermissionError("HTTP 429")
        if page.get_by_text("Verify you are human", exact=False).count():
            raise PermissionError("Human verification")
        if host == "winline.kz" and page.get_by_text(
                re.compile(r"^(Access denied|Доступ запрещ[её]н|Forbidden|HTTP ERROR 403)$", re.I)
        ).count():
            raise PermissionError("Public document access restricted")
        if denied:
            if host == "winline.kz" and result["access_response"]["resource_type"] == "fetch":
                save_visible_winline_rows()
            raise PermissionError("HTTP 403")

    stage = "navigation"
    page.on("response", check_response)
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout)
        http_status = response.status if response else None
        if host == "winline.kz" and http_status in (403, 429):
            raise PermissionError(f"HTTP {http_status} on public document")
        check_access()
        rows = page.locator(ROW_SELECTORS[host])
        stage = "match_rows"
        rows.first.wait_for(state="attached", timeout=timeout)
        if host == "1xbet.kz":
            stage = "odds"
            odds = rows.locator(".ui-market__value")
            try:
                odds.first.wait_for(state="attached", timeout=timeout)
            except BrowserTimeout:
                check_access()
                result.update(status="odds_timeout", diagnostic={
                    "stage": stage, "http_status": http_status,
                    "match_rows": rows.count(), "odds_elements": odds.count(),
                })
        stage = "extract"
        found = {}
        result.update(at=datetime.now(timezone.utc).isoformat(), rows=[])
        for _ in range(35):
            check_access()
            for row in rows.evaluate_all(EXTRACT, host):
                if row["url"].startswith(url.rstrip("/") + "/"):
                    found[row["url"]] = row
            result["rows"] = list(found.values())
            if host == "1xbet.kz":
                break
            if host == "olimpbet.kz":
                viewport = rows.first.evaluate("""el => {
                  for (let p=el.parentElement; p; p=p.parentElement)
                    if (p.clientHeight > 80 && getComputedStyle(p).overflowY === 'auto') {
                      const r=p.getBoundingClientRect();
                      return {bottom:p.scrollTop+p.clientHeight >= p.scrollHeight-4, y:r.top+r.height/2};
                    }
                  return {bottom:true};
                }""")
                if viewport["bottom"]:
                    break
                links = page.locator('a[data-testid^="line-events-event-competitors-"]')
                offset = links.evaluate_all("""(links,y) => links.map((e,i) => [i,Math.abs(e.getBoundingClientRect().top-y)])
                  .sort((a,b)=>a[1]-b[1])[0][0]""", viewport["y"])
                links.nth(offset).press("PageDown", timeout=timeout)
                page.wait_for_timeout(pause)
            else:
                count = rows.count()
                rows.last.press("PageDown", timeout=timeout)
                page.wait_for_timeout(pause)
                if rows.count() <= count:
                    result["status"] = "no_more_rows_after_scroll"
                    break
        else:
            result["status"] = "scroll_limit"
        check_access()
        result.setdefault("status", "captured" if found else "no_prematch_rows")
        if result.get("background_warnings"):
            if not found or not any(row.get("odds") for row in found.values()):
                raise PermissionError("HTTP 403 with no accessible public odds")
            if result["status"] in ("captured", "no_more_rows_after_scroll"):
                result["status"] = "captured_with_background_403"
    except BrowserTimeout:
        check_access()
        if result.get("background_warnings") and not any(
                row.get("odds") for row in result.get("rows", [])):
            raise PermissionError("HTTP 403 with no accessible public odds") from None
        result["status"] = "timeout"
        result["diagnostic"] = {
            "stage": stage, "path": urlsplit(page.url).path,
            "match_rows": page.locator(ROW_SELECTORS[host]).count() if stage != "navigation" else None,
        }
    finally:
        result["elapsed_seconds"] = round(monotonic() - started, 3)
        page.remove_listener("response", check_response)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pages", type=Path, default=ROOT / "fixtures" / "browser-pages.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--pause-ms", type=int, default=1200)
    parser.add_argument("--timeout-ms", type=int, default=15000)
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    queue = json.loads(args.pages.read_text(encoding="utf-8"))
    if any(urlsplit(url).scheme != "https" or urlsplit(url).netloc not in ROW_SELECTORS for url in queue):
        parser.error("В очереди допустимы только HTTPS URL трёх букмекеров")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    observations = json.loads(args.out.read_text(encoding="utf-8")) if args.out.exists() else {}
    with sync_playwright() as pw:
        with pw.chromium.launch(headless=False) as browser:
            page = browser.new_context().new_page()
            for url in queue:
                if observations.get(url, {}).get("status") in ("captured", "no_more_rows_after_scroll", "captured_with_background_403"):
                    continue
                result = observations[url] = {"rows": []}
                try:
                    collect(page, url, args.timeout_ms, args.pause_ms, result)
                except PermissionError as exc:
                    result.update(status="access_restricted", error=str(exc))
                    try:
                        page.screenshot(path=args.out.with_suffix(".png"), timeout=3000)
                    except BrowserTimeout:
                        logging.warning("Не удалось сохранить скриншот ограничения")
                    break
                finally:
                    tmp = args.out.with_suffix(".tmp")
                    tmp.write_text(json.dumps(observations, ensure_ascii=False, indent=2), encoding="utf-8")
                    tmp.replace(args.out)
                logging.info("%s %s %s", url, result["status"], len(result["rows"]))
                page.wait_for_timeout(args.pause_ms)


if __name__ == "__main__":
    main()
