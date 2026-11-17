#!/bin/bash
cd "$(dirname "$0")"
set +e
./run.sh "$@"
code=$?
if [ "$code" -ne 0 ]; then
  echo
  echo "CleanName s'est arrêté avec le code $code"
  read -n 1 -s -r -p "Appuyez sur une touche pour fermer..."
  echo
fi
exit "$code"
