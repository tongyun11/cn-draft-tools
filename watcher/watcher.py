# xiaoheihe-cli background watcher: polls jobs\*.json, runs xhh_operator only.
import json, os, re, subprocess, sys, time, traceback
from datetime import datetime

BASE = r"D:\xiaoheihe-cli"
JOBS = os.path.join(BASE, "jobs")
DONE = os.path.join(JOBS, "done")
PY = os.path.join(BASE, ".venv", "Scripts", "python.exe")
LOG = os.path.join(BASE, "watcher.log")
PROXY_KEYS = ["HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","NO_PROXY","http_proxy","https_proxy","all_proxy","no_proxy"]
ALLOWED_FIRST = re.compile(r"^[A-Za-z][A-Za-z0-9_-]*$")

def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(datetime.now().isoformat(timespec="seconds") + " " + msg + "\n")
    except Exception:
        pass

def run_job(path):
    name = os.path.splitext(os.path.basename(path))[0]
    result_path = os.path.join(DONE, name + ".result.json")
    started = datetime.now().isoformat(timespec="seconds")
    out = {"job": name, "started_at": started}
    try:
        with open(path, encoding="utf-8") as f:
            job = json.load(f)
        args = job.get("args")
        if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
            raise ValueError("job.args must be a non-empty list of strings")
        tool_peek = job.get("tool", "xiaoheihe")
        if tool_peek != "wechat" and not ALLOWED_FIRST.match(args[0]):
            raise ValueError("first arg must be a plain subcommand name")
        for a in args:
            if "\x00" in a or "\n" in a or "\r" in a:
                raise ValueError("args must not contain NUL/newline")
        timeout = job.get("timeout", 900)
        if not isinstance(timeout, (int, float)) or timeout <= 0 or timeout > 3600:
            timeout = 900
        env = dict(os.environ)
        for k in PROXY_KEYS:
            env.pop(k, None)
        env["PYTHONIOENCODING"] = "utf-8"
        tool = job.get("tool", "xiaoheihe")
        out["tool"] = tool
        if tool == "toutiao":
            env["TT_HOME"] = r"D:\toutiao-cli\tt-home"
            cmd = [PY, r"D:\toutiao-cli\tt_operator.py"] + args
            cwd = r"D:\toutiao-cli"
        elif tool == "wechat":
            # Strict: only --markdown <file under D:\\wechat-cli\\incoming>,
            # fixed theme/color/profile, --submit = save draft only.
            if len(args) != 2 or args[0] != "--markdown":
                raise ValueError("wechat args must be [--markdown, <incoming .md path>]")
            md_path = os.path.realpath(args[1])
            incoming = os.path.realpath(r"D:\wechat-cli\incoming")
            if os.path.commonpath([md_path, incoming]) != incoming or not md_path.lower().endswith(".md"):
                raise ValueError("wechat markdown must be a .md file under D:\\wechat-cli\\incoming")
            if not os.path.isfile(md_path):
                raise ValueError("wechat markdown file not found")
            env["PATH"] = r"D:\wechat-cli" + ";" + env.get("PATH", "")
            env["WECHAT_BROWSER_CHROME_PATH"] = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
            cmd = [r"D:\wechat-cli\bun.exe",
                   r"D:\wechat-cli\baoyu-post-to-wechat\scripts\wechat-article.ts",
                   "--markdown", md_path, "--theme", "simple", "--color", "blue",
                   "--submit", "--profile", r"D:\wechat-cli\chrome-profile"]
            cwd = r"D:\wechat-cli\baoyu-post-to-wechat\scripts"
        elif tool == "xiaoheihe":
            env["XHH_OPERATOR_HOME"] = os.path.join(BASE, "xhh-home")
            cmd = [PY, "-m", "xhh_operator"] + args
            cwd = BASE
        else:
            raise ValueError("unknown tool: " + str(tool))
        out["args"] = args
        log("run " + name + ": " + " ".join(args))
        p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out["exit_code"] = p.returncode
        out["stdout"] = p.stdout
        out["stderr"] = p.stderr
    except subprocess.TimeoutExpired as e:
        out["exit_code"] = -1
        out["stdout"] = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        out["stderr"] = "timeout"
    except Exception as e:
        out["exit_code"] = -2
        out["stdout"] = ""
        out["stderr"] = traceback.format_exc()
    out["finished_at"] = datetime.now().isoformat(timespec="seconds")
    tmp = result_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    os.replace(tmp, result_path)
    try:
        os.replace(path, os.path.join(DONE, name + ".job.json"))
    except Exception:
        try: os.remove(path)
        except Exception: pass
    log("done " + name + " exit=" + str(out.get("exit_code")))

def main():
    os.makedirs(DONE, exist_ok=True)
    # single instance lock
    lock_path = os.path.join(BASE, "watcher.lock")
    lock_f = open(lock_path, "a+")
    try:
        import msvcrt
        msvcrt.locking(lock_f.fileno(), msvcrt.LK_NBLCK, 1)
    except Exception:
        log("another watcher running, exit")
        return
    log("watcher started pid=" + str(os.getpid()))
    with open(os.path.join(BASE, "watcher.pid"), "w") as f:
        f.write(str(os.getpid()))
    while True:
        try:
            names = sorted(n for n in os.listdir(JOBS) if n.endswith(".json"))
            for n in names:
                p = os.path.join(JOBS, n)
                if os.path.isfile(p):
                    run_job(p)
        except Exception:
            log(traceback.format_exc())
        time.sleep(2)

if __name__ == "__main__":
    main()
