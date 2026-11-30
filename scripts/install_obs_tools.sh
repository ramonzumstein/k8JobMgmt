#!/usr/bin/env bash
# Install promtool and kubeconform into .tools/bin or $TOOLS_DIR. Safe to rerun.
source "$(dirname "$0")/../environment/lib.sh"
need curl
need tar

TOOLS_DIR="${TOOLS_DIR:-$ROOT/.tools/bin}"
# versions.env pins kubeconform with a leading v. Same default here.
KUBECONFORM_VERSION="${KUBECONFORM_VERSION:-v0.8.0}"
mkdir -p "$TOOLS_DIR"

case "$(uname -s)" in
  Linux) os=linux ;;
  Darwin) os=darwin ;;
  *) echo "unsupported OS: $(uname -s)" >&2; exit 1 ;;
esac
case "$(uname -m)" in
  x86_64 | amd64) arch=amd64 ;;
  aarch64 | arm64) arch=arm64 ;;
  *) echo "unsupported CPU: $(uname -m)" >&2; exit 1 ;;
esac

tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

if [ ! -x "$TOOLS_DIR/promtool" ] || ! "$TOOLS_DIR/promtool" --version 2>&1 | grep -q "version $PROMTOOL_VERSION"; then
  log "promtool $PROMTOOL_VERSION"
  name="prometheus-$PROMTOOL_VERSION.$os-$arch"
  curl -fsSL "https://github.com/prometheus/prometheus/releases/download/v$PROMTOOL_VERSION/$name.tar.gz" \
    | tar -xz -C "$tmp" "$name/promtool"
  install -m 0755 "$tmp/$name/promtool" "$TOOLS_DIR/promtool"
fi

if [ ! -x "$TOOLS_DIR/kubeconform" ] || ! "$TOOLS_DIR/kubeconform" -v 2>&1 | grep -q "$KUBECONFORM_VERSION"; then
  log "kubeconform $KUBECONFORM_VERSION"
  curl -fsSL "https://github.com/yannh/kubeconform/releases/download/$KUBECONFORM_VERSION/kubeconform-$os-$arch.tar.gz" \
    | tar -xz -C "$tmp" kubeconform
  install -m 0755 "$tmp/kubeconform" "$TOOLS_DIR/kubeconform"
fi

"$TOOLS_DIR/promtool" --version | head -1
"$TOOLS_DIR/kubeconform" -v
