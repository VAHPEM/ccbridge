{{- define "product.meta" -}}
{{- $reserved := list "default" "products" "machine" "watch" "kube-system" "kube-public" "kube-node-lease" -}}
{{- if has .Release.Name $reserved -}}{{- fail (printf "%s is not a name for a product" .Release.Name) -}}{{- end -}}
namespace: {{ .Release.Name }}
labels:
  app.kubernetes.io/part-of: {{ .Release.Name }}
  app.kubernetes.io/managed-by: {{ .Release.Service }}
{{- end -}}

{{- define "product.container" -}}
allowPrivilegeEscalation: false
capabilities:
  drop: [ALL]
{{- end -}}

{{- /* How a pod signs in to the database. */ -}}
{{- define "product.pgenv" -}}
- {name: PGHOST, value: db}
- {name: PGUSER, value: product}
- {name: PGDATABASE, value: product}
- name: PGPASSWORD
  valueFrom:
    secretKeyRef: {name: db, key: password}
{{- end -}}

{{- /* What both storing scripts do when they end: nothing half-made stays, and a full folder is told. */ -}}
{{- define "product.unstored" -}}
free=$(df -k --output=avail . | tail -n 1); rm -f "$file.part"; [ -e "$file" ] || echo "no copy was stored; free in the folder of the dumps: $((free / 1024)) MB$([ "$free" -ge 1024 ] || echo ", IT IS FULL")"
{{- end -}}

{{- /* One dump: written beside, read back whole, then named. Call with dict "root" $ "kind" "nightly", "final" or "before";
       with "image" when another one than that of the values makes it. Of its own kind the newest stay; "final" cleans up nightly ones. */ -}}
{{- define "product.dumppod" -}}
{{- $db := .root.Values.database -}}
{{- $kind := .kind -}}
{{- $clean := "nightly" -}}
{{- $keep := $db.dump.keep -}}
{{- if eq .kind "before" }}{{ $clean = "before" }}{{ $keep = 5 }}{{ end -}}
metadata:
  labels: {role: dump}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  enableServiceLinks: false
  securityContext:
    runAsNonRoot: true
    runAsUser: {{ $db.dump.user }}
    runAsGroup: {{ $db.dump.group }}
    seccompProfile: {type: RuntimeDefault}
  containers:
    - name: dump
      image: {{ .image | default $db.image }}
      command:
        - bash
        - -euc
        - |
          umask 077
          cd /dumps
          for i in $(seq 60); do pg_isready -q && break; sleep 1; done
          file="{{ .root.Release.Name }}-$(date -u +%Y%m%dT%H%M%SZ)-{{ $kind }}.dump"
          trap '{{ include "product.unstored" . }}' EXIT
          pg_dump --format=custom --file="$file.part"
          pg_restore --file=/dev/null "$file.part"
          mv "$file.part" "$file"
          echo "wrote $file, $(stat -c %s "$file") bytes"
          ls -1 | grep -E -- '-{{ $clean }}\.dump$' | sort | head -n -{{ $keep }} | xargs -r rm -f --
      env:
        {{- include "product.pgenv" .root | nindent 8 }}
      resources:
        requests: {cpu: 10m, memory: 64Mi}
        limits: {cpu: "1", memory: 256Mi, ephemeral-storage: 256Mi}
      securityContext:
        {{- include "product.container" .root | nindent 8 }}
      volumeMounts:
        - {name: dumps, mountPath: /dumps}
  volumes:
    - name: dumps
      persistentVolumeClaim: {claimName: dumps}
{{- end -}}

{{- /* Database dumps and copies of the files lie in one folder. */ -}}
{{- define "product.dumpsvolume" -}}
# The dumps lie in a plain folder of the machine and stay there when the product goes.
apiVersion: v1
kind: PersistentVolume
metadata:
  name: {{ .Release.Name }}-dumps
  labels:
    app.kubernetes.io/part-of: {{ .Release.Name }}
spec:
  capacity: {storage: 1Gi}
  accessModes: [ReadWriteOnce]
  persistentVolumeReclaimPolicy: Retain
  storageClassName: ""
  claimRef: {namespace: {{ .Release.Name }}, name: dumps}
  hostPath:
    path: {{ .Values.database.dump.folder }}/{{ .Release.Name }}
    type: Directory
---
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: dumps
  {{- include "product.meta" . | nindent 2 }}
spec:
  accessModes: [ReadWriteOnce]
  storageClassName: ""
  volumeName: {{ .Release.Name }}-dumps
  resources:
    requests: {storage: 1Gi}
{{- end -}}

{{- /* One copy of the files. The product's image makes it, as the product's user and beside the running product; the owner of
       the dumps' folder, who cannot read the product's files, stores it. Nothing is stored when the command fails.
       Call with dict "root" $ "kind" "nightly", "final" or "before"; with "copy", the copying container of the nightly job
       that is in the cluster now, and "image" when not the values but the running version makes it. */ -}}
{{- define "product.copypod" -}}
{{- $db := .root.Values.database -}}
{{- $files := .root.Values.files -}}
{{- $image := .image | default $db.image -}}
{{- $kind := .kind -}}
{{- $clean := "nightly" -}}
{{- $keep := $db.dump.keep -}}
{{- if eq .kind "before" }}{{ $clean = "before" }}{{ $keep = 5 }}{{ end -}}
metadata:
  labels: {role: copy}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  enableServiceLinks: false
  securityContext:
    runAsNonRoot: true
    runAsUser: {{ $db.dump.user }}
    runAsGroup: {{ $db.dump.group }}
    seccompProfile: {type: RuntimeDefault}
  initContainers:
    # As in the product's own pod: nothing of the product runs before the network rules are there.
    - name: wait
      image: {{ $image }}
      command: [sleep, "2"]
      resources:
        requests: {cpu: 10m, memory: 16Mi}
        limits: {cpu: 200m, memory: 64Mi, ephemeral-storage: 64Mi}
      securityContext:
        {{- include "product.container" .root | nindent 8 }}
    {{- if .copy }}
    {{- list .copy | toYaml | nindent 4 }}
    {{- else }}
    - name: copy
      image: {{ .root.Values.image }}
      command:
        - sh
        - -euc
        - |
          umask 022
          "$@" > /handover/copy
        - sh
        {{- range $files.dump }}
        - {{ . | quote }}
        {{- end }}
      {{- with .root.Values.env }}
      env:
        {{- range $name, $value := . }}
        - {name: {{ $name | quote }}, value: {{ $value | toString | quote }}}
        {{- end }}
      {{- end }}
      resources:
        requests: {cpu: 10m, memory: 64Mi}
        limits: {cpu: "1", memory: 512Mi, ephemeral-storage: {{ .root.Values.resources.disk }}}
      securityContext:
        runAsUser: {{ .root.Values.user }}
        runAsGroup: {{ .root.Values.user }}
        {{- include "product.container" .root | nindent 8 }}
      volumeMounts:
        # Not read-only: SQLite takes its locks in files beside the database, also to read.
        - {name: files, mountPath: {{ $files.path | quote }}}
        - {name: handover, mountPath: /handover}
    {{- end }}
  containers:
    - name: store
      image: {{ $image }}
      command:
        - bash
        - -euc
        - |
          umask 077
          cd /dumps
          file="{{ .root.Release.Name }}-$(date -u +%Y%m%dT%H%M%SZ)-{{ $kind }}.files"
          trap '{{ include "product.unstored" . }}' EXIT
          [ -s /handover/copy ] || { echo "the command wrote nothing: no copy"; exit 1; }
          cp /handover/copy "$file.part"
          sync "$file.part"
          cmp /handover/copy "$file.part"
          mv "$file.part" "$file"
          echo "wrote $file, $(stat -c %s "$file") bytes"
          ls -1 | grep -E -- '-{{ $clean }}\.files$' | sort | head -n -{{ $keep }} | xargs -r rm -f --
      resources:
        requests: {cpu: 10m, memory: 64Mi}
        limits: {cpu: "1", memory: 256Mi, ephemeral-storage: 256Mi}
      securityContext:
        {{- include "product.container" .root | nindent 8 }}
      volumeMounts:
        - {name: handover, mountPath: /handover, readOnly: true}
        - {name: dumps, mountPath: /dumps}
  volumes:
    - name: files
      persistentVolumeClaim: {claimName: files}
    - name: dumps
      persistentVolumeClaim: {claimName: dumps}
    - name: handover
      emptyDir: {}
{{- end -}}
