# Shared helpers for the m1-ci local pre-commit hooks.
#
# These hooks run the SAME pinned tool binaries that the CI reusable workflow
# installs, so a developer's pre-commit run matches CI exactly. The pinned
# versions live in ../tools.env (the single source of truth).
#
# The tool binary is downloaded once from the tool repo's public GitHub release
# (the default verification step needs an authenticated GitHub CLI) and cached
# under $M1_CI_CACHE (default ~/.cache/m1-ci/bin), keyed by tool+version, so
# subsequent runs are instant. If no prebuilt asset exists for the host
# platform, it falls back to `cargo install` from the pinned tag.

set -euo pipefail

HOOKS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$HOOKS_DIR/.." && pwd)"
CACHE_DIR="${M1_CI_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/m1-ci/bin}"

# Owner of a tool's GitHub repo. Every tool lives under C-Nucifora except
# m1-project and m1-can (nedlane) — the release-download/attestation/source URLs are
# per-tool for that reason.
tool_owner() {
  case "$1" in
    m1-project) echo "nedlane" ;;
    m1-can) echo "nedlane" ;;
    *) echo "C-Nucifora" ;;
  esac
}

# Read M1_<KEY>_VERSION from tools.env (e.g. tool_version LINT -> v0.9.0).
tool_version() {
  local var="M1_${1}_VERSION" line
  line="$(grep -E "^${var}=" "$REPO_DIR/tools.env" | head -n1)" || true
  if [ -z "$line" ]; then
    echo "m1-ci hook: ${var} not found in tools.env" >&2
    exit 1
  fi
  printf '%s\n' "${line#*=}"
}

# Map the host OS/arch to the release asset suffix published by the tool repos.
# Published targets: aarch64-apple-darwin, x86_64-pc-windows-msvc.exe,
# x86_64-unknown-linux-gnu. Anything else returns empty -> cargo fallback.
asset_suffix() {
  local os arch
  os="$(uname -s)"
  arch="$(uname -m)"
  case "$os" in
    Darwin)
      case "$arch" in
        arm64 | aarch64) echo "aarch64-apple-darwin" ;;
        *) echo "" ;; # Intel macs build from source
      esac
      ;;
    Linux)
      case "$arch" in
        x86_64 | amd64) echo "x86_64-unknown-linux-gnu" ;;
        *) echo "" ;;
      esac
      ;;
    MINGW* | MSYS* | CYGWIN* | Windows_NT)
      case "$arch" in
        x86_64 | amd64) echo "x86_64-pc-windows-msvc.exe" ;;
        *) echo "" ;;
      esac
      ;;
    *) echo "" ;;
  esac
}

# Shared with the install action. Check only a trusted cache entry, an
# accepted release download or a successful source build. Keep arbitrary
# program output out of logs. Status 2 means the evaluator could not start
# (typically an incompatible glibc), so a source build may help.
check_tool_version() {
  local binary="$1" tool="$2" version="$3" actual name number help_text
  if ! actual="$("$binary" --version 2>/dev/null)"; then
    if [ "$tool" = m1-eval ] && [ -z "$actual" ]; then return 2; fi
    return 1
  fi
  actual="${actual%$'\r'}"
  name="${actual%% *}"
  number="${actual#* }"
  if [ "$version" = latest ]; then
    # Only the action's unresolved latest override has no concrete tag.
    [[ "$number" =~ ^[0-9]+\.[0-9]+\.[0-9]+([-+][0-9A-Za-z.+-]+)?$ ]] || return 1
  else
    [ "$number" = "${version#v}" ] || return 1
  fi
  if [ "$tool" = m1-cfg-export ] && [ "$name" = m1-typecheck ]; then
    # Clap prints the package name for both binaries in this release.
    help_text="$("$binary" --help 2>/dev/null)" || return 1
    [[ "$help_text" == *--missing-only* ]] || return 1
  else
    [ "$name" = "$tool" ] || return 1
  fi
}

# A release can ship several binaries. The optional second argument identifies
# the package whose pin, release assets and source tag supply this binary.
ensure_tool() {
  local tool="$1" package="${2:-$1}" version suffix asset url dest owner
  owner="$(tool_owner "$package")"
  version="$(tool_version "$(printf '%s' "${package#m1-}" | tr '[:lower:]' '[:upper:]')")" || return $?
  suffix="$(asset_suffix)"

  local ext="" probe=0
  case "$suffix" in *.exe) ext=".exe" ;; esac
  dest="$CACHE_DIR/${tool}-${version}${ext}"

  mkdir -p "$CACHE_DIR" || return $?

  # The Linux evaluator may require a newer glibc than the developer has.
  # Probe verified downloads and cache hits before selecting the binary.
  if [ -x "$dest" ]; then
    check_tool_version "$dest" "$tool" "$version" || probe=$?
    if [ "$probe" -eq 0 ]; then
      printf '%s\n' "$dest"
      return 0
    elif [ "$probe" -ne 2 ]; then
      echo "m1-ci hook: cached $tool failed its version check (expected $version). Move '${dest##*/}' out of the cache and retry." >&2
      return 1
    fi
    echo "m1-ci hook: cached $tool cannot start on this host. Building $version from source." >&2
  elif [ -n "$suffix" ]; then
    asset="${tool}-${suffix}"
    url="https://github.com/${owner}/${package}/releases/download/${version}/${asset}"
    echo "m1-ci hook: fetching ${tool} ${version} ($suffix)…" >&2
    trap 'rm -f "$dest.tmp"' INT TERM
    if curl -fsSL -o "$dest.tmp" "$url"; then
      # A downloaded binary is never executed unverified (#87). With an
      # authenticated gh, verify GitHub-native build provenance (mirrors the
      # CI install action). Without one, REFUSE the download — the only
      # bypass is the explicit, loudly-warned M1_CI_ALLOW_UNVERIFIED=1.
      if command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
        # Classify failures (#48): a missing attestation (release predates the
        # pipeline) warns and proceeds; a REAL verification failure from an
        # authenticated gh (tampered asset, wrong repo) refuses the binary.
        if _att_out=$(gh attestation verify "$dest.tmp" --repo "${owner}/${package}" 2>&1); then
          echo "m1-ci hook: verified build provenance for ${tool} ${version}." >&2
        elif grep -qiE 'no attestations found|HTTP 404|Not Found' <<<"$_att_out"; then
          echo "m1-ci hook: warning: no build provenance for ${tool} ${version} (predates attestation); proceeding." >&2
        else
          echo "m1-ci hook: ERROR: build-provenance verification failed for ${tool} ${version}; refusing to use the binary." >&2
          printf '%s\n' "$_att_out" >&2
          rm -f "$dest.tmp"
          trap - INT TERM
          return 1
        fi
      elif [ "${M1_CI_ALLOW_UNVERIFIED:-}" = "1" ]; then
        echo "m1-ci hook: WARNING: executing UNVERIFIED download of ${tool} ${version} (M1_CI_ALLOW_UNVERIFIED=1 set; no authenticated gh to verify build provenance)." >&2
      else
        echo "m1-ci hook: ERROR: cannot verify build provenance for ${tool} ${version}: the GitHub CLI is unavailable or unauthenticated, so the downloaded binary will not be executed." >&2
        echo "m1-ci hook: remedies: install + authenticate the GitHub CLI (gh auth login); or build from the pinned source tag by uninstalling the prebuilt path (cargo present, no asset); or set M1_CI_ALLOW_UNVERIFIED=1 to accept the unverified download." >&2
        rm -f "$dest.tmp"
        trap - INT TERM
        return 1
      fi
      chmod +x "$dest.tmp" || return $?
      check_tool_version "$dest.tmp" "$tool" "$version" || probe=$?
      if [ "$probe" -eq 0 ]; then
        mv "$dest.tmp" "$dest" || return $?
        trap - INT TERM
        printf '%s\n' "$dest"
        return 0
      elif [ "$probe" -ne 2 ]; then
        echo "m1-ci hook: downloaded $tool failed its version check (expected $version)." >&2
        rm -f "$dest.tmp"
        trap - INT TERM
        return 1
      fi
      echo "m1-ci hook: $tool cannot start on this host. Building $version from source." >&2
    else
      echo "m1-ci hook: no prebuilt ${tool} for this platform; building from source…" >&2
    fi
    trap - INT TERM
    rm -f "$dest.tmp"
  else
    echo "m1-ci hook: no prebuilt asset target for $(uname -s)/$(uname -m); building ${tool} from source…" >&2
  fi

  # Fallback: cargo install the pinned tag into the cache dir.
  # Callers use command substitution, where Bash may clear errexit.
  if ! command -v cargo >/dev/null 2>&1; then
    echo "m1-ci hook: cannot install ${tool}: no prebuilt binary and cargo is not available." >&2
    exit 1
  fi
  local targets=("$package")
  if [ "$package" != "$tool" ]; then
    targets=(--bin "$tool" "$package")
  fi
  cargo install --locked --git "https://github.com/${owner}/${package}.git" --tag "$version" \
    --root "$CACHE_DIR/cargo-${tool}-${version}" "${targets[@]}" >&2 || return $?
  local built="$CACHE_DIR/cargo-${tool}-${version}/bin/${tool}${ext}"
  if ! check_tool_version "$built" "$tool" "$version"; then
    echo "m1-ci hook: source build of $tool failed its version check (expected $version)." >&2
    return 1
  fi
  cp "$built" "$dest" || return $?
  printf '%s\n' "$dest"
}

# Build in the bundled crate so Cargo never reads the project's own config.
run_can_inventory() {
  local target
  target="${CARGO_TARGET_DIR:-$CACHE_DIR/can-inventory}"
  mkdir -p "$target"
  target="$(cd "$target" && pwd)"
  if ! (
    cd "$REPO_DIR/examples/can-inventory" || exit 2
    cargo build --quiet --locked --release --target-dir "$target"
  ); then
    echo "Could not build the CAN inventory. Check Cargo, Rust and the C compiler." >&2
    exit 2
  fi
  exec "$target/release/can-inventory" "$@"
}
