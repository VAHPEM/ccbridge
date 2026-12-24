#!/bin/sh
# Installs or updates what watches the products, in the namespace "watch" of the cluster kubectl points at.
#   WATCH_EMAIL=you@example.org [WATCH_URL=http://...] ./install.sh   (WATCH_URL: give it on every run)
# Safe to run again. Secrets are made here on the first run and never printed. Needs kubectl, helm, openssl.
set -eu
cd "$(dirname "$0")"
. ./versions.env
say() { printf '%s\n' "$*" >&2; }
k() { kubectl -n watch "$@"; }

if ! k get secret watch-secrets >/dev/null 2>&1; then
  : "${WATCH_EMAIL:?set WATCH_EMAIL: the address the first person signs in with}"
  case $WATCH_EMAIL in *[!A-Za-z0-9@._+-]*) say "WATCH_EMAIL has a character that is not allowed"; exit 2;; esac
  kubectl get namespace watch >/dev/null 2>&1 || kubectl create namespace watch >/dev/null
  r() { openssl rand -hex "$1"; }
  pg=$(r 24) s3=$(r 24)
  # Through standard input: nothing secret on a command line (ps) or in a file.
  kubectl create -f - >/dev/null <<EOF
apiVersion: v1
kind: Secret
metadata: {name: watch-secrets, namespace: watch}
stringData:
  salt: "$(r 24)"
  encryption-key: "$(r 32)"
  nextauth-secret: "$(r 32)"
  POSTGRES_USER: postgres
  POSTGRES_PASSWORD: "$pg"
  POSTGRES_DB: langfuse
  USERDB_USER: langfuse
  USERDB_PASSWORD: "$pg"
  clickhouse-password: "$(r 24)"
  default: "$(r 24)"
  s3-user: langfuse
  s3-password: "$s3"
  seaweedfs_s3_config: '{"identities":[{"name":"langfuse","credentials":[{"accessKey":"langfuse","secretKey":"$s3"}],"actions":["Admin","Read","Write","List","Tagging"]}]}'
  login-email: "$WATCH_EMAIL"
  login-password: "$(r 12)"
  project-public-key: "pk-lf-$(r 16)"
  project-secret-key: "sk-lf-$(r 16)"
EOF
  say "made the secrets (namespace watch, Secret watch-secrets)"
fi

kubectl apply -f network.yaml -f logs/victorialogs.yaml -f langfuse/clickhouse.yaml -f prometheus/kube-state-metrics.yaml >/dev/null
k rollout status statefulset/clickhouse --timeout=5m >&2

tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
helm pull langfuse --repo "$LANGFUSE_CHART_URL" --version "$LANGFUSE_CHART_VERSION" -d "$tmp"
chart=$tmp/langfuse-$LANGFUSE_CHART_VERSION.tgz
echo "$LANGFUSE_CHART_SHA256  $chart" | sha256sum -c - >/dev/null || { say "the chart is not the one that was checked: stopped"; exit 1; }
helm upgrade --install langfuse "$chart" -n watch -f langfuse/values.yaml \
  ${WATCH_URL:+--set-string "langfuse.nextauth.url=$WATCH_URL"} --wait --timeout 15m >/dev/null
./keep-days.sh
./project.sh factory
k rollout status statefulset/victoria-logs --timeout=5m >&2
k rollout status daemonset/vlagent --timeout=5m >&2
say "ready. The password for the first sign-in:"
say "  kubectl -n watch get secret watch-secrets -o jsonpath='{.data.login-password}' | base64 -d"
