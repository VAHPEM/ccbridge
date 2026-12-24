#!/bin/sh
# Gives a product (or anything else) a project of its own in Langfuse:   ./project.sh NAME...     NAME = the product's namespace
# Without a name: makes the known ones again where they are missing. install.sh runs it for "factory".
# From then on what the namespace NAME sends lands in the project NAME; a namespace without one lands in "products".
# The product gets nothing and changes nothing. Keys are made here, kept in the Secret watch-projects and never printed.
set -eu
cd "$(dirname "$0")"
k() { kubectl -n watch "$@"; }
for n in "$@"; do
  case $n in ''|-*|*-|*[!a-z0-9-]*|products|watch) echo "not a name for a project: '$n' (small letters, digits, -)" >&2; exit 2;; esac
  [ ${#n} -le 60 ] || { echo "the name is too long: $n" >&2; exit 2; }
done
k get secret watch-projects >/dev/null 2>&1 || k create secret generic watch-projects >/dev/null
names() { k get secret watch-projects -o go-template='{{range $name, $v := .data}}{{$name}}
{{end}}'; }
known=$(names)
all=$(printf '%s\n' $known "$@" | sort -u)

# Langfuse makes a project only at its own start (LANGFUSE_INIT_*). So a second copy starts inside the pod of the pages, on
# a port of its own, and is stopped once the key works; the pages stay up. The key goes in by standard input.
MAKE='read -r sk
works() { K=$sk P=$0 node -e "fetch(\"http://localhost:3000/api/public/projects\",{headers:{Authorization:\"Bearer \"+process.env.K,\"langfuse-project-id\":process.env.P}}).then(r=>process.exit(r.status==200?0:r.status==401||r.status==403?1:2),()=>process.exit(2))"; }
rc=0; works || rc=$?
[ $rc = 0 ] && exit 0
[ $rc = 1 ] || { echo "Langfuse does not answer" >&2; exit 1; }
LANGFUSE_INIT_PROJECT_ID=$0 LANGFUSE_INIT_PROJECT_NAME=$0 LANGFUSE_INIT_PROJECT_PUBLIC_KEY=pk-lf-$1 LANGFUSE_INIT_PROJECT_SECRET_KEY=$sk \
  LANGFUSE_AUTO_POSTGRES_MIGRATION_DISABLED=true LANGFUSE_AUTO_CLICKHOUSE_MIGRATION_DISABLED=true \
  PORT=3999 HOSTNAME=127.0.0.1 NODE_OPTIONS=--max-old-space-size=512 ./web/entrypoint.sh node ./web/server.js >/dev/null 2>&1 &
copy=$!
trap "kill -9 $copy 2>/dev/null" EXIT   # a plain kill lets it linger and hold the port
i=0
while [ $i -lt 45 ]; do
  sleep 2
  node -e "fetch(\"http://127.0.0.1:3999/api/public/health\").catch(()=>0)"
  works && exit 0
  i=$((i+1))
done
echo "the project $0 was not made" >&2
exit 1'

for n in $all; do
  if ! printf '%s\n' $known | grep -qxF -- "$n"; then
    printf '{"stringData":{"%s":"sk-lf-%s"}}' "$n" "$(openssl rand -hex 16)" | k patch secret watch-projects --patch-file /dev/stdin >/dev/null
  fi
  { k get secret watch-projects -o "jsonpath={.data.$n}" | base64 -d; echo; } |
    k exec -i deployment/langfuse-web -- sh -c "$MAKE" "$n" "$(openssl rand -hex 16)"
done

# The collector's part that depends on the projects. ${file:...} is read by the collector itself: no key in here.
exporter() { cat <<EOF
      otlp_http/$1:
        traces_endpoint: http://langfuse-web:3000/api/public/otel/v1/traces
        headers: {Authorization: "Bearer \${file:/keys/$1}", langfuse-project-id: "$1", x-langfuse-ingestion-version: "4"}
        retry_on_failure: {max_interval: 15s, max_elapsed_time: 15m}   # Langfuse is away: kept in memory this long
        sending_queue: {sizer: bytes, queue_size: 40000000, num_consumers: 2, batch: {flush_timeout: 2s, sizer: bytes, min_size: 500000, max_size: 2000000}}
EOF
}
{
  cat <<EOF
apiVersion: v1
kind: ConfigMap
metadata: {name: traces-projects, namespace: watch}
data:
  projects.yaml: |
    exporters:
EOF
  exporter products
  for n in $all; do exporter "$n"; done
  cat <<EOF
    connectors:
      routing:
        default_pipelines: [traces/products]
        error_mode: ignore
        table:
          - {context: resource, condition: 'attributes["k8s.namespace.name"] == "products"', pipelines: [traces/products]}
EOF
  for n in $all; do [ "$n" = factory ] || echo "          - {context: resource, condition: 'attributes[\"k8s.namespace.name\"] == \"$n\"', pipelines: [traces/$n]}"; done
  # The entry is called _in: no namespace has a _, so no project's pipeline can have the same name.
  cat <<EOF
    service:
      pipelines:
        traces/_in: {receivers: [otlp/products], processors: [memory_limiter, resource/forget, k8s_attributes, transform/products], exporters: [routing]}
        traces/products: {receivers: [routing], exporters: [otlp_http/products]}
EOF
  for n in $all; do
    if [ "$n" = factory ]; then echo "        traces/factory: {receivers: [otlp/factory], processors: [memory_limiter, transform/factory], exporters: [otlp_http/factory]}"
    else echo "        traces/$n: {receivers: [routing], exporters: [otlp_http/$n]}"; fi
  done
} | kubectl apply -f - >/dev/null
kubectl apply -f traces/collector.yaml >/dev/null
k rollout restart deployment/traces >/dev/null   # it reads its list only at its start; what it still holds is sent first
k rollout status deployment/traces --timeout=3m >&2
echo "projects: products" $all >&2
