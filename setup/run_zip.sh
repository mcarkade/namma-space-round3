#!/usr/bin/env bash
# Give this script and the prepared ZIP to the operator. Use a fresh destination.
set -euo pipefail
if [ "$#" -lt 2 ]; then
  echo "Usage: bash run_zip.sh ARCHIVE.zip NEW_DIRECTORY [namma.sh arguments...]" >&2
  exit 2
fi
archive=$(realpath "$1")
dest=$2
shift 2
mkdir -- "$dest"
python3 -m zipfile -e "$archive" "$dest"
cd "$dest/namma_space"
for checksum in namma.sif.sha256 namma-image.tar.gz.sha256; do
  if [ -f "$checksum" ]; then sha256sum -c "$checksum"; fi
done
echo "Build $(cat REVISION) in $PWD"
exec bash namma.sh "$@"
