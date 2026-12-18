#!/bin/sh
# Download the document fonts (SIL Open Font License) from the npm registry,
# verify each archive against a pinned SHA-256, and keep only the files the
# theme uses.  Usage: fetch-fonts.sh <destination-dir>
set -eu
DEST="${1:?usage: fetch-fonts.sh <destination-dir>}"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
mkdir -p "$DEST"

# package  version  sha256
cat > "$TMP/fonts.lock" <<'LOCK'
inter 5.3.2 1bfd2e0c28f3de8d2b7eb73b5e5d1aca4ac3ebccf75372a590c6b780f403b713
plus-jakarta-sans 5.3.1 b6c77e83229eaa95dc89441a229fe015366194e7455140f80619c5f98f804a52
jetbrains-mono 5.3.1 c9b170431b710b6b45b9753fff28d00aeffd16f5985767862060ad8c93caffcd
LOCK

while read -r pkg ver sum; do
  tgz="$TMP/$pkg-$ver.tgz"
  curl -fsSL --retry 4 -o "$tgz" "https://registry.npmjs.org/@fontsource/$pkg/-/$pkg-$ver.tgz"
  echo "$sum  $tgz" | sha256sum -c - >/dev/null
  tar -xzf "$tgz" -C "$TMP" package/LICENSE package/files
  cp "$TMP/package/LICENSE" "$DEST/LICENSE-$pkg.txt"
  # latin subset only; weights the theme references
  for f in "$TMP"/package/files/"$pkg"-latin-*-normal.woff2 "$TMP"/package/files/"$pkg"-latin-400-italic.woff2; do
    [ -f "$f" ] && cp "$f" "$DEST/"
  done
  rm -rf "$TMP/package"
  echo "fonts: $pkg $ver ok"
done < "$TMP/fonts.lock"
