"""botlib.py — shared plumbing for the price bots (data-reliability round, 12 Dec 2026).

Everything here is boring on purpose:
  • http()            GET with retries + exponential backoff; never raises
  • commit_regen()    idempotent write to the working branch: reset to the remote tip, REBUILD the files,
                      commit only if they changed, push; on a race, start again from the new tip (max 4 tries)
  • publish_orphan()  one-commit branch (force-push) for files that change every few minutes (no history bloat)
  • gh helpers        workflow runs / dispatch / issues through the GitHub CLI that the runner already has
No third-party name is ever written into a field an app displays.
"""
import datetime as dt, json, os, subprocess, sys, time, urllib.error, urllib.request

UA = "Mozilla/5.0 (compatible; asaar-data-bot/3.0; +https://github.com/asaarapp/petrol-prices)"
REPO = os.environ.get("REPO") or os.environ.get("GITHUB_REPOSITORY", "asaarapp/petrol-prices")
BRANCH = os.environ.get("GITHUB_REF_NAME") or "main"
ON_MAIN = BRANCH == "main"


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def utcnow():
    return dt.datetime.now(dt.timezone.utc)


def iso_utc(t=None):
    return (t or utcnow()).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(v):
    """ISO string (any offset, or naive = UTC), epoch seconds or epoch ms → aware UTC datetime, else None."""
    if v is None or v == "":
        return None
    try:
        if isinstance(v, (int, float)):
            return dt.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, dt.timezone.utc)
        s = str(v).strip().replace("Z", "+00:00")
        if len(s) == 16 and s[10] == " ":          # "YYYY-MM-DD HH:MM" = UAE local (old gold.json/fx.json format)
            return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=dt.timezone(dt.timedelta(hours=4))).astimezone(dt.timezone.utc)
        if len(s) == 10:
            return dt.datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc)
        t = dt.datetime.fromisoformat(s)
        return (t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)).astimezone(dt.timezone.utc)
    except Exception:
        return None


def http(url, kind="json", tries=3, timeout=20, headers=None):
    """GET → parsed JSON / text / bytes, or None. Backoff 2 s, 6 s. 404/410 are final."""
    h = {"User-Agent": UA, "Accept": "application/json, text/html;q=0.9, */*;q=0.5"}
    h.update(headers or {})
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
            if kind == "bytes":
                return raw
            text = raw.decode("utf-8", "replace")
            return json.loads(text) if kind == "json" else text
        except urllib.error.HTTPError as e:
            log("HTTP", e.code, url)
            if e.code in (404, 410):
                return None
        except Exception as e:
            log("fetch failed", url, type(e).__name__, str(e)[:120])
        if i < tries - 1:
            time.sleep(2 + 4 * i)
    return None


def load(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save(path, data, compact=False):
    with open(path, "w", encoding="utf-8") as f:
        if compact:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(data, f, ensure_ascii=False, indent=1)
            f.write("\n")


# ------------------------------------------------------------------ git
def git(*a, cwd=None):
    return subprocess.run(["git", *a], capture_output=True, text=True, cwd=cwd)


def _who(name):
    return ["-c", f"user.name={name}", "-c", f"user.email={name}@users.noreply.github.com"]


def commit_regen(files, msg, build, bot="prices-bot"):
    """Idempotent write: start from the remote tip, rebuild, commit if changed, push. Returns True on success
    (also when nothing changed). build() writes the files and returns False to abort (keep the old files)."""
    for attempt in range(4):
        git("fetch", "-q", "origin", BRANCH)
        git("reset", "-q", "--hard", f"origin/{BRANCH}")
        if build() is False:
            return True
        git("add", "--", *files)
        if git("diff", "--cached", "--quiet").returncode == 0:
            log("no change:", ", ".join(files))
            return True
        git(*_who(bot), "commit", "-q", "-m", msg)
        r = git("push", "-q", "origin", f"HEAD:{BRANCH}")
        if r.returncode == 0:
            log("pushed:", msg)
            return True
        log("push race, retry", attempt + 1, r.stderr.strip()[:160])
        time.sleep(3 + 7 * attempt)
    log("push failed after retries:", msg)
    return False


def publish_orphan(branch, files, msg, bot="data-bot"):
    """Replace `branch` with ONE commit holding exactly `files` ({name: text}). Force-push; no history."""
    d = f"_orphan_{branch}"
    os.makedirs(d, exist_ok=True)
    for name, text in files.items():
        with open(os.path.join(d, name), "w", encoding="utf-8") as f:
            f.write(text)
    if not os.path.isdir(os.path.join(d, ".git")):
        git("init", "-q", "-b", branch, cwd=d)
        git("remote", "add", "origin", git("remote", "get-url", "origin").stdout.strip(), cwd=d)
    git("update-ref", "-d", "HEAD", cwd=d)
    git("add", "-A", cwd=d)
    git(*_who(bot), "commit", "-q", "-m", msg, cwd=d)
    hdr = git("config", "--get", "http.https://github.com/.extraheader").stdout.strip()
    auth = ["-c", f"http.https://github.com/.extraheader={hdr}"] if hdr else []
    for attempt in range(3):
        r = git(*auth, "push", "-q", "-f", "origin", f"HEAD:refs/heads/{branch}", cwd=d)
        if r.returncode == 0:
            return True
        log("orphan push failed", branch, r.stderr.strip()[:160])
        time.sleep(3 + 5 * attempt)
    return False


def read_branch_file(branch, name):
    """File from another branch of this repo (fresh fetch), or None."""
    if git("fetch", "-q", "--depth", "1", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}").returncode != 0:
        return None
    r = git("show", f"origin/{branch}:{name}")
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except Exception:
        return None


# ------------------------------------------------------------------ GitHub (gh CLI is on every hosted runner)
def gh(*a):
    try:
        return subprocess.run(["gh", *a], capture_output=True, text=True, timeout=60)
    except Exception as e:
        log("gh failed", type(e).__name__, e)
        return subprocess.CompletedProcess(a, 1, "", str(e))


def gh_json(*a):
    r = gh(*a)
    try:
        return json.loads(r.stdout) if r.returncode == 0 else None
    except Exception:
        return None


ACTIVE = ("queued", "in_progress", "waiting", "pending", "requested")


def runs(workflow, n=8):
    j = gh_json("api", f"repos/{REPO}/actions/workflows/{workflow}/runs?branch={BRANCH}&per_page={n}")
    return (j or {}).get("workflow_runs", []) if j is not None else None


def run_active(workflow, exclude_id=None):
    r = runs(workflow)
    if r is None:
        return None
    return any(x.get("status") in ACTIVE and str(x.get("id")) != str(exclude_id) for x in r)


def last_run_time(workflow):
    r = runs(workflow, 3)
    if not r:
        return None
    return max(parse_time(x.get("run_started_at") or x.get("created_at")) for x in r)


def dispatch(workflow):
    r = gh("workflow", "run", workflow, "--repo", REPO, "--ref", BRANCH)
    log("dispatch", workflow, "ok" if r.returncode == 0 else ("failed " + r.stderr.strip()[:160]))
    return r.returncode == 0


LABEL = "data-health"


def open_issues():
    j = gh_json("issue", "list", "--repo", REPO, "--state", "open", "--label", LABEL, "--limit", "100",
                "--json", "number,title")
    return j if j is not None else None


def upsert_issue(title, body):
    """Open one issue per problem title (deduplicated). Returns the number or None."""
    if not ON_MAIN:
        log("[test branch] would open issue:", title)
        return None
    ex = open_issues()
    if ex is None:
        return None
    for i in ex:
        if i["title"] == title:
            return i["number"]
    gh("label", "create", LABEL, "--repo", REPO, "--color", "B60205", "--description", "Automatic data check", "--force")
    r = gh("issue", "create", "--repo", REPO, "--title", title, "--body", body, "--label", LABEL)
    log("issue opened:", title, r.stdout.strip() or r.stderr.strip()[:160])
    return r.stdout.strip()


def close_issue(title, comment):
    if not ON_MAIN:
        return
    for i in open_issues() or []:
        if i["title"] == title:
            gh("issue", "close", str(i["number"]), "--repo", REPO, "--comment", comment)
            log("issue closed:", title)
