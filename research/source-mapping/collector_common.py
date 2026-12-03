"""Shared collection utilities. Only public/authorized API access."""
import datetime as dt
import json
import pathlib
import re
import shutil
import subprocess
import time
import unicodedata

ROOT = pathlib.Path(__file__).resolve().parent
UTC = dt.timezone.utc
SPORTS = ("football", "hockey", "basketball", "tennis", "volleyball")
MAPPING = json.loads((ROOT / "source_mapping.json").read_text(encoding="utf-8"))


def norm(text):
    return " ".join(re.sub(r"[^\w]+", " ", unicodedata.normalize("NFKC", str(text)).casefold()).split())


def target(source, sport, ident, name, country="", path=""):
    """Select named senior competitions, not friendlies or lower divisions."""
    t = norm(" ".join((str(country), str(name), str(path))))
    if re.search(r"\b(?:friendl\w*|exhibition\w*|товарищ\w*|выставоч\w*|charity|благотвор\w*|virtual|esports|кибер\w*|statistics round|статистика|u\s?\d{2}|youth|junior|молодеж\w*|резерв\w*)\b", t):
        return False
    if sport in ("football", "hockey") and re.search(r"\b(?:women|female|женщины|женский|женская|жен)\b", t):
        return False
    known = any(row["sport"] == sport and str(ident) in row.get(source, []) for row in MAPPING["competitions"])
    if sport == "tennis":
        # Doubles and mixed are retained as workload context, never predictions.
        if re.search(r"\b(?:itf|utr|world tennis|challenger men|atp challenger|челленджер)\b", t):
            return False
        return known or bool(re.search(r"\b(?:atp|wta|challenger women|australian open|roland garros|wimbledon|us open|олимпиад\w*|olympic\w*)\b", t))
    if known:
        return True
    if re.search(r"\b(?:world cup|world championship|eurobasket|afrobasket|americup|asia cup|asian cup|africa cup of nations|copa america|gold cup|olympic\w*|чемпионат мира|кубок мира|чемпионат европы|чемпионат азии|чемпионат африки|кубок африки|кубок азии|кубок америки|олимпиад\w*)\b", t):
        return not bool(re.search(r"\b(?:club|клубный|клубов|division [123]|дивизион [123])\b", t))
    if sport == "football":
        if re.search(r"\b(?:uefa nations league|лига наций|uefa champions league|uefa europa league|uefa conference league|лига чемпионов uefa|лига европы uefa|лига конференций uefa|europe champions league|europe europa league|europe conference league)\b", t):
            return True
        if re.search(r"\b(?:europe|европа|uefa)\b.*\b(?:euro|евро)\b", t):
            return True
        if re.search(r"\b(?:cup|кубок|league 2|league two|лига 2|division 3|segunda b|serie c|regionalliga|primavera|2 liga|challenge league)\b", t) and not re.search(r"\b(?:france|франция)\b.*\b(?:ligue 2|лига 2)\b",t):
            return False
        rules = (
            (r"england|англия",r"premier league|championship|league one|премьер лига|чемпионшип|лига 1|1 я лига|апл"),
            (r"germany|германия",r"bundesliga|бундеслига"),
            (r"spain|испания",r"laliga|la liga|laliga2|segunda|ла лига|сегунда"),
            (r"italy|италия",r"serie a|serie b|серия a|серия b|серия а|серия б"),
            (r"netherlands|нидерланды",r"eredivisie|эредивизи"),
            (r"france|франция",r"ligue 1|ligue 2|лига 1|лига 2"),
            (r"portugal|португалия",r"primeira liga|liga portugal|примейра"),
            (r"turkey|турция",r"super lig|superliga|суперлига"),
            (r"saudi arabia|саудовская аравия",r"professional league|pro league|premier league|spl|премьер лига"),
            (r"russia|россия",r"premier league|премьер лига|рпл"),
            (r"switzerland|швейцария",r"super league|суперлига"),
            (r"usa|united states|сша",r"mls"),
        )
        if re.search(r"\b(?:3 bundesliga|3 лига|3 liga|liga 3|liga portugal 2|mls next|premier league 2|u23|reserve)\b", t):
            return False
        return any(re.search(r"\b(?:"+c+r")\b",t) and re.search(r"\b(?:"+l+r")\b",t) for c,l in rules)
    if sport == "hockey":
        return bool(re.search(r"\b(?:nhl|ahl|khl|нхл|ахл|кхл|kontinental hockey league)\b", t)) and not bool(re.search(r"\b(?:cup|кубок|all star|звезд)\b", t))
    if sport == "volleyball":
        if re.search(r"\b(?:cev cup|cev champions league|challenge cup|кубок екв|кубок челлендж|лига чемпионов|europe champions league|europe challenge cup|europe cev cup|volleyball nations league|vnl|лига наций|world league|мировая лига|european championship|eurovolley)\b", t) and not re.search(r"\b(?:upvl|dream|pro league)\b", t):
            return True
        rules = (
            (r"russia|россия", r"superliga|superleague|super league|суперлига"),
            (r"poland|польша", r"plusliga|plus liga|плюслига|tauron liga|таурон лига"),
            (r"germany|германия", r"1 bundesliga|bundesliga|бундеслига"),
            (r"turkey|турция", r"efeler|sultanlar|эфелер|султанлар|суперлига"),
            (r"brazil|бразилия", r"superliga|superliga a|суперлига"),
            (r"argentina|аргентина", r"liga argentina|liga femenina|лига аргентина"),
            (r"japan|япония", r"sv league|св лига"),
            (r"south korea|южная корея", r"v league|volleyball league|championship|v лига|в лига"),
            (r"france|франция", r"ligue a|pro a|liga a|лига a|лига а|saforelle"),
            (r"italy|италия", r"superlega|serie a1|серия a1|серия а1"),
            (r"spain|испания", r"superliga|superliga femenina|суперлига"),
        )
    else:
        if re.search(r"\b(?:nba|euroleague|eurocup|евролига|еврокубок|basketball champions league|europe champions league|лига чемпионов|vtb united league|единая лига втб)\b", t) and not re.search(r"\b(?:g league|g лига|cup|кубок|all star)\b", t.replace("eurocup","").replace("еврокубок","")):
            return True
        rules = (
            (r"spain|испания", r"liga acb|acb|liga femenina endesa|lf endesa|лига acb"),
            (r"italy|италия", r"lega a|serie a1|serie a|серия a1|серия а1|серия а"),
            (r"russia|россия", r"premier league women|премьер лига женщины"),
            (r"turkey|турция", r"bsl|kbsl|super league|суперлига"),
            (r"france|франция", r"lnb elite|lnb|pro a|elite|ligue feminine|lfb|про a|про а"),
            (r"australia|австралия", r"nbl|wnbl"),
        )
    if re.search(r"\b(?:division [23]|league [234]|liga [234]|лига [234]|2 bundesliga|serie a2|серия а2|elite 2|second|segunda|university|regional|кубок|cup)\b", t):
        return False
    return any(re.search(r"\b(?:"+c+r")\b", t) and re.search(r"\b(?:"+l+r")\b", t) for c,l in rules)


def doubles(name):
    return bool(re.search(r"\b(?:doubles|mixed|пары|парный|микст)\b", norm(name)))


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")


class Run:
    def __init__(self, source):
        self.now = dt.datetime.now(UTC)
        self.root = pathlib.Path("research_raw") / source / self.now.strftime("%Y%m%dT%H%M%S_%fZ")
        self.root.mkdir(parents=True)
        self.curl = shutil.which("curl.exe") or shutil.which("curl")
        self.report = dict(source=source, started_utc=self.now.isoformat(), complete_run=False,
                           full_tz_coverage_verified=False, requests=[], errors=[], coverage={})
        self.blocked = False

    def issue(self, message):
        self.report["errors"].append(str(message))
        print("INCOMPLETE:", message, flush=True)

    def get(self, file, url, body=None, headers=None):
        if self.blocked:
            raise RuntimeError("Access denied or rate limited; stop collection")
        if not self.curl:
            raise RuntimeError("curl not found")
        dest = self.root / file
        dest.parent.mkdir(parents=True, exist_ok=True)
        cmd = [self.curl, "-sS", "--compressed", "--max-time", "60", "-w", "%{http_code}", "-o", str(dest)]
        for key, value in (headers or {}).items():
            cmd += ["-H", f"{key}: {value}"]
        if body is not None:
            cmd += ["-H", "Content-Type: application/json", "--data-binary", json.dumps(body)]
        p = subprocess.run(cmd + [url], capture_output=True, text=True, encoding="utf-8", errors="replace")
        status = p.stdout.strip()
        self.report["requests"].append(dict(file=str(file), http=status, exit=p.returncode,
                                            observed_utc=dt.datetime.now(UTC).isoformat()))
        print(status, file, flush=True)
        time.sleep(0.5)
        if status in ("401", "403", "429"):
            self.blocked = True
        if p.returncode or status != "200":
            raise RuntimeError(f"{file}: HTTP {status}, curl {p.returncode}")
        return dest.read_bytes()

    def get_json(self, file, url, **kwargs):
        return json.loads(self.get(file, url, **kwargs))

    def attempt(self, fn, *args, **kwargs):
        if self.blocked:
            raise RuntimeError("Access denied or rate limited; stop collection")
        try:
            return fn(*args, **kwargs)
        except (RuntimeError, OSError, ValueError, KeyError, TypeError, IndexError, StopIteration) as exc:
            self.issue(exc)
            if self.blocked:
                raise
            return None

    def finish(self):
        self.report["finished_utc"] = dt.datetime.now(UTC).isoformat()
        self.report["complete_run"] = not self.report["errors"] and not self.blocked
        write(self.root / "manifest.json", self.report)
        return 0 if self.report["complete_run"] else 1


def main(source, collect):
    run = Run(source)
    try:
        collect(run)
    except KeyboardInterrupt:
        run.issue("Interrupted by operator")
    except Exception as exc:
        run.issue(exc)
    finally:
        status = run.finish()
    return status
