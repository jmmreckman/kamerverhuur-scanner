#!/usr/bin/env bash
# Draait op de VPS (via ssh vanuit .github/workflows/android.yml): ondertekent de
# zojuist gebouwde, ongetekende APK met de vaste sleutel van Steenhub en zet hem
# klaar als data/app/steenhub.apk (download via steenhub.nl/app). De sleutel wordt
# bij de eerste keer gemaakt en staat ALLEEN hier (data/app/steenhub.keystore) -
# nooit in git. Zonder dezelfde sleutel kan een nieuwe versie niet over de oude
# heen worden geïnstalleerd, dus: niet weggooien.
set -euo pipefail
D=/opt/kamerverhuur-scanner/deploy/data/app
cd "$D"
docker run --rm -m 400m -v "$D":/w -w /w eclipse-temurin:17-jre sh -c '
  set -e
  if [ ! -f steenhub.keystore ]; then
    head -c 24 /dev/urandom | base64 | tr -d "/+=" > keystore.pass
    keytool -genkeypair -keystore steenhub.keystore -storetype PKCS12 -storepass "$(cat keystore.pass)" \
      -alias steenhub -keyalg RSA -keysize 2048 -validity 10000 -dname "CN=Steenhub"
  fi
  java -jar inbox/apksigner.jar sign --ks steenhub.keystore --ks-pass file:keystore.pass \
    --ks-key-alias steenhub --out inbox/getekend.apk inbox/app-release-unsigned.apk
  java -jar inbox/apksigner.jar verify inbox/getekend.apk
  keytool -list -v -keystore steenhub.keystore -storepass "$(cat keystore.pass)" -alias steenhub \
    | sed -n "s/^.*SHA256: //p" > fingerprint.txt
'
chmod 600 steenhub.keystore keystore.pass
mv inbox/getekend.apk steenhub.apk
chmod 644 steenhub.apk fingerprint.txt
rm -f inbox/app-release-unsigned.apk inbox/apksigner.jar inbox/getekend.apk.idsig
echo "Getekend: $(ls -la steenhub.apk) - vingerafdruk $(cat fingerprint.txt)"
