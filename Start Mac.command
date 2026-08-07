#!/bin/bash
# ===================================================================
#  Iowa Districting Machine - double-click to run.
#
#  Sets up whatever is missing (Python packages, Node packages), then
#  starts the app and opens it in your browser. Safe to run again; it
#  skips anything already done.
#
#  If double-clicking does nothing, run this once in Terminal:
#      chmod +x "Start Mac.command"
# ===================================================================
set -u
cd "$(dirname "$0")"

echo
echo "  Iowa Districting Machine"
echo "  ======================="
echo

LOG="$(cd "$(dirname "$0")" && pwd)/last-run-log.txt"
{
  echo "Iowa Districting Machine - run log"
  date
  echo "folder: $(pwd)"
  echo "uname : $(uname -a)"
  echo
} > "$LOG" 2>/dev/null || true

fail() {
  {
    echo "==== FAILED ===="
    echo "PATH=$PATH"
    echo "python: ${PY_CMD:-none}   node: $(command -v node 2>/dev/null || echo none)"
    echo "brew  : ${BREW:-none}"
  } >> "$LOG" 2>/dev/null || true
  echo
  echo "  Something went wrong above. Nothing was damaged - you can"
  echo "  close this window and try again."
  echo
  echo "  Details were also saved to:"
  echo "      $LOG"
  echo
  read -r -p "  Press return to close. " _
  exit 1
}

# A double-clicked .command runs a non-interactive shell, which never reads
# .zshrc or .bash_profile. Anything installed by Homebrew, nvm, fnm or volta is
# therefore invisible unless we go looking for it.
add_path() {
  [ -d "$1" ] || return 0
  case ":$PATH:" in *":$1:"*) ;; *) PATH="$1:$PATH" ;; esac
}
for d in /opt/homebrew/bin /usr/local/bin "$HOME/.local/bin" "$HOME/.volta/bin"; do
  add_path "$d"
done
for d in "$HOME"/.nvm/versions/node/*/bin \
         "$HOME"/Library/Application\ Support/fnm/node-versions/*/installation/bin; do
  add_path "$d"
done
export PATH

# Last resort: ask a real login shell where it keeps things. Which invocation
# works depends on where the user set PATH, so try the plausible ones.
BORROWED=""
find_via_login_shell() {
  local found
  for attempt in "/bin/zsh -lic" "/bin/zsh -lc" "/bin/bash -lc"; do
    found=$($attempt "command -v $1" 2>/dev/null | tail -1)
    if [ -n "$found" ] && [ -x "$found" ]; then
      add_path "$(dirname "$found")"
      export PATH
      BORROWED="$found"
      return 0
    fi
  done
  return 1
}

PY_CMD=""
for c in python3 python; do
  if command -v "$c" >/dev/null 2>&1; then PY_CMD="$c"; break; fi
done
if [ -z "$PY_CMD" ]; then
  find_via_login_shell python3
  command -v python3 >/dev/null 2>&1 && PY_CMD=python3
fi
# Offer to install what is missing rather than sending people away to do it.
BREW=""
for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
  [ -x "$b" ] && BREW="$b" && break
done
command -v brew >/dev/null 2>&1 && BREW="$(command -v brew)"

ask() {
  local answer
  printf "  %s [y/N] " "$1"
  read -r answer </dev/tty 2>/dev/null || return 1
  case "$answer" in [Yy]*) return 0 ;; *) return 1 ;; esac
}

offer_install() {   # $1 = brew formula, $2 = friendly name, $3 = download page
  echo "  $2 is required and was not found."
  echo
  if [ -n "$BREW" ]; then
    if ask "Install $2 now with Homebrew?"; then
      echo
      echo "  Installing $2. This can take a few minutes..."
      "$BREW" install "$1" || return 1
      add_path /opt/homebrew/bin
      add_path /usr/local/bin
      export PATH
      return 0
    fi
  else
    echo "  Homebrew is not installed, so this cannot install $2 for you."
    echo "  Opening the download page - install it, then run this again."
    echo
    if ask "Open $3 now?"; then open "$3"; fi
  fi
  return 1
}

if [ -z "$PY_CMD" ]; then
  if offer_install python3 "Python" "https://www.python.org/downloads/"; then
    command -v python3 >/dev/null 2>&1 && PY_CMD=python3
  fi
fi
if [ -z "$PY_CMD" ]; then
  echo
  echo "  [X] Still cannot find Python. Install it from"
  echo "      https://www.python.org/downloads/ and run this again."
  fail
fi

if ! command -v node >/dev/null 2>&1; then
  find_via_login_shell node
fi
if ! command -v node >/dev/null 2>&1; then
  offer_install node "Node.js" "https://nodejs.org/" || true
fi
if ! command -v node >/dev/null 2>&1; then
  echo
  echo "  [X] Still cannot find Node.js. Install the LTS build from"
  echo "      https://nodejs.org/ and run this again."
  echo
  echo "      A copy bundled inside a code editor will not do - it is not on"
  echo "      the system PATH, so nothing outside that editor can use it."
  fail
fi

# Borrowing an editor's private node works, but it can move or vanish when the
# editor updates, so say so rather than letting it fail mysteriously later.
case "$BORROWED" in
  *"Application Support"*|*.app/*)
    echo "  ! Using the copy of node bundled with a code editor:"
    echo "      $BORROWED"
    echo "    It works for now, but install Node.js properly when you get a"
    echo "    chance - https://nodejs.org/ or 'brew install node'."
    echo
    ;;
esac

if [ ! -x ".venv/bin/python" ]; then
  echo "  Creating the Python environment, one moment..."
  "$PY_CMD" -m venv .venv || fail
fi

if ! .venv/bin/python -c "import ortools" >/dev/null 2>&1; then
  echo "  Installing the solver (OR-Tools). This takes a minute the first time..."
  .venv/bin/python -m pip install --quiet --upgrade pip || fail
  .venv/bin/python -m pip install --quiet ortools || fail
fi

if [ ! -d "web/node_modules" ]; then
  echo "  Installing the web packages. This takes a minute the first time..."
  (cd web && npm install --silent) || fail
fi

if [ ! -f "web/dist/index.html" ]; then
  echo "  Building the interface..."
  (cd web && npm run build --silent) || fail
fi

echo
echo "  Starting. Your browser will open at http://localhost:5175"
echo "  Leave this window open while you use the app; close it to stop."
echo
cd web
# Not exec: if node dies immediately, exec would replace this shell and the
# window would vanish with the reason. stderr is kept so it can be logged.
node server/index.js --serve-dist --open 2> "$LOG.server"
code=$?
cd ..
if [ "$code" -ne 0 ]; then
  echo
  echo "  The app stopped unexpectedly (exit code $code)."
  [ -s "$LOG.server" ] && cat "$LOG.server"
  {
    echo "==== server exited $code ===="
    [ -s "$LOG.server" ] && cat "$LOG.server"
  } >> "$LOG" 2>/dev/null || true
  fail
fi
echo
echo "  The app has stopped. You can close this window."
echo
read -r -p "  Press return to close. " _
