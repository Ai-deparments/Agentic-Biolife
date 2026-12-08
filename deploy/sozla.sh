#!/usr/bin/env bash
# SUN-HIGHTECH AI operatori: o'rnatish yoki qayta sozlash (Ubuntu 22.04/24.04; sinov uchun WSL ham bo'ladi).
# Adamari bilan bitta serverda ham ishlaydi: alohida port (9093), alohida SIP hisoblar, alohida servislar —
# Adamari sozlamalariga faqat "#include" qatori qo'shiladi.
#
#   cd ~/sun_hightech && cp .env.example .env && nano .env && sudo bash deploy/sozla.sh
#
# .env dagi server sozlamalari (ixtiyoriy): SETUP_FIREWALL=1 (ufw), ADMIN_IP (SSH faqat shu IP'lardan),
# SSH_HARDEN=1 (faqat kalit bilan kirish), ALERT_YOQ=0 (Telegram ogohlantirishsiz o'rnatish — tavsiya etilmaydi).
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
# BIOLIFE (Kumush'dan): bu nusxa Biolife yoki Kumush repo'si bo'lsa (deploy/biolife yoki deploy/kumush bor) — to'xtaydi:
# bu Sun skripti /opt/sunhightech ga yozadi va umumiy serverdagi Sun-Hightech'ni buzadi.
# Biolife uchun FAQAT: sudo bash deploy/biolife/install.sh (ORNATISH.md)
if [ -d "$SRC/deploy/biolife" ] || [ -d "$SRC/deploy/kumush" ]; then
  echo "  ⛔ Bu Sun-Hightech repo'si emas: deploy/sozla.sh Sun-Hightech'niki (/opt/sunhightech) — ishlatilmaydi."
  echo "     Biolife uchun: sudo bash deploy/biolife/install.sh --dry-run   (ORNATISH.md)"
  exit 1
fi
APP=/opt/sunhightech
U=sunop
[ "$(id -u)" = 0 ] || { echo "sudo bilan ishga tushiring: sudo bash deploy/sozla.sh"; exit 1; }
[ -f "$SRC/.env" ] || { echo ".env yo'q:  cp .env.example .env  va to'ldiring (ORNATISH.md)"; exit 1; }
chmod 600 "$SRC/.env"                                          # kalit va parollar — faqat egasiga
sed -i 's/\r$//' "$SRC/.env" "$SRC"/deploy/*.sh "$SRC"/deploy/*.service "$SRC"/deploy/*.timer 2>/dev/null || true
umask 027

# .env dan bitta qiymat (oxirgisi; qo'shtirnoqsiz). Topilmasa — bo'sh (set -e ni buzmaydi)
envget() { { grep -E "^[[:space:]]*${1}[[:space:]]*=" "$SRC/.env" || true; } | tail -n1 | cut -d= -f2- \
  | sed -e 's/^[[:space:]]*//' -e 's/[[:space:]]*$//' -e 's/^["'\'']//' -e 's/["'\'']$//'; }
yes_() { case "$(echo "${1:-}" | tr '[:upper:]' '[:lower:]')" in 1|true|yes|ha) return 0 ;; *) return 1 ;; esac; }

# Ogohlantirishsiz ishlab chiqarish yo'q: bot yoki SIP o'lsa hech kim bilmaydi (POYDEVOR 7.2 #11)
if [ -z "$(envget ALERT_TG_TOKEN)" ] || [ -z "$(envget ALERT_TG_CHAT)" ]; then
  if [ "$(envget ALERT_YOQ)" = "0" ]; then
    echo "  ⚠ ALERT_TG_TOKEN/ALERT_TG_CHAT yo'q, ALERT_YOQ=0 — Telegram ogohlantirishlarisiz o'rnatilmoqda"
  else
    cat <<'EOF'
  ⛔ .env da ALERT_TG_TOKEN va ALERT_TG_CHAT yo'q.
     Bot, Asterisk yoki SIP ishlamay qolsa sizga xabar keladigan Telegram kanali kerak (sun_health, watchdog):
       1) Telegram'da @BotFather -> /newbot -> tokenni ALERT_TG_TOKEN= ga yozing
       2) botga biror narsa yozing, keyin https://api.telegram.org/bot<TOKEN>/getUpdates dagi "chat":{"id":...}
          ni ALERT_TG_CHAT= ga yozing (yoki: venv/bin/python sozlash_linux.py)
     Ataylab ogohlantirishsiz o'rnatish uchun .env ga ALERT_YOQ=0 yozing.
EOF
    exit 1
  fi
fi

echo "== 1/9 Paketlar"
# apt yangilanishi Asterisk va botni ish vaqtida restart qilmasin (POYDEVOR 3.3, SA-08): needrestart faqat ro'yxat
install -d -m 755 /etc/needrestart/conf.d
cat > /etc/needrestart/conf.d/sun.conf <<'EOF'
# SUN-HIGHTECH: apt yangilanishlari servislarni (asterisk, bot) o'zi restart qilmasin — faqat ro'yxat ko'rsatadi
$nrconf{restart} = 'l';
EOF
chmod 644 /etc/needrestart/conf.d/sun.conf
export NEEDRESTART_MODE=l DEBIAN_FRONTEND=noninteractive
apt-get update -q
PKGS="python3-venv rsync"
command -v asterisk >/dev/null 2>&1 || PKGS="$PKGS asterisk"
if yes_ "$(envget SETUP_FIREWALL)" && ! command -v ufw >/dev/null 2>&1; then PKGS="$PKGS ufw"; fi
apt-get install -y -q $PKGS

echo "== 2/9 Swap"
# Xotira tugasa OOM-killer Asterisk yoki botni o'ldiradi (SA-09): swap yo'q bo'lsa 1 GB swapfile
if [ -z "$(swapon --show --noheadings 2>/dev/null || true)" ]; then
  if [ ! -f /swapfile ]; then
    { fallocate -l 1G /swapfile 2>/dev/null || dd if=/dev/zero of=/swapfile bs=1M count=1024 status=none; } \
      && chmod 600 /swapfile && mkswap /swapfile >/dev/null || echo "  ⚠ swapfile yaratilmadi"
  fi
  if [ -f /swapfile ] && swapon /swapfile 2>/dev/null; then
    grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
    echo "  1 GB swap yoqildi (/swapfile)"
  else
    echo "  ⚠ swap yoqilmadi (konteyner/VPS cheklovi bo'lishi mumkin)"
  fi
else
  echo "  swap bor — tegilmadi"
fi
echo "vm.swappiness=10" > /etc/sysctl.d/99-sun.conf
chmod 644 /etc/sysctl.d/99-sun.conf
sysctl -q -p /etc/sysctl.d/99-sun.conf 2>/dev/null || true

echo "== 3/9 Kod: $SRC -> $APP"
mkdir -p "$APP"
if [ "$SRC" != "$APP" ]; then
  rsync -a --exclude venv --exclude data --exclude __pycache__ --exclude timing_logs --exclude tts_cache_live \
    --exclude tts_cache_voicelab --exclude .git \
    "$SRC/" "$APP/"
fi
git -c safe.directory="$SRC" -C "$SRC" describe --always --tags --dirty > "$APP/VERSION" 2>/dev/null \
  || echo "noma'lum" > "$APP/VERSION"
echo "  versiya: $(cat "$APP/VERSION")"

echo "== 4/9 Foydalanuvchi va Python"
# sunop asterisk guruhiga KIRMAYDI (Adamari va boshqa SIP parollarini o'qiy olmasin): faqat "sunspool" guruhi orqali
# o'z papkalariga (qo'ng'iroq ma'lumoti, call-file) kiradi
getent group sunspool >/dev/null || groupadd --system sunspool
id -u "$U" >/dev/null 2>&1 || useradd --system --home "$APP" --shell /usr/sbin/nologin "$U"
usermod -aG sunspool "$U"
gpasswd -d "$U" asterisk >/dev/null 2>&1 || true
cd "$APP"
[ -x venv/bin/python ] || python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
mkdir -p data timing_logs tts_cache_live tts_cache_voicelab

echo "== 5/9 Asterisk sozlamalari (.env dan)"
SHARED=0
grep -q "Adamari" /etc/asterisk/pjsip.conf 2>/dev/null && SHARED=1
venv/bin/python -m sunop.asterisk_conf --env "$APP/.env" --out /etc/asterisk
chown root:asterisk /etc/asterisk/pjsip_sun.conf && chmod 640 /etc/asterisk/pjsip_sun.conf
# Keraksiz modullar (chan_sip, IAX2, lua/ael ...): "noload" [modules] bo'limiga — fayl oxiriga emas (POYDEVOR 2.3)
venv/bin/python -m sunop.asterisk_conf --modules /etc/asterisk/modules.conf
# Qo'ng'iroq ma'lumoti: Asterisk (egasi) yozadi, bot (sunspool) o'qib o'chiradi
install -d -o asterisk -g sunspool -m 2770 /var/lib/asterisk/calls_sun
# Chiquvchi: dialer call-file yozadi (sunspool), Asterisk (egasi) o'qiydi va arxivlaydi
install -d -o asterisk -g sunspool /var/spool/asterisk/outgoing /var/spool/asterisk/outgoing_done
chgrp sunspool /var/spool/asterisk/outgoing /var/spool/asterisk/outgoing_done
chmod 2775 /var/spool/asterisk/outgoing
chmod 2755 /var/spool/asterisk/outgoing_done
install -d -o "$U" -g sunspool -m 2770 /var/spool/asterisk/tmp_sun

echo "== 6/9 Servislar"
chown -R "$U:$U" "$APP"
chmod 750 "$APP"
chmod 600 "$APP/.env"
# unitlar, root skriptlari (/usr/local/sbin), sun_health sudoers, daemon-reload, timerlar (deploy/units.sh)
# shellcheck source=deploy/units.sh
. deploy/units.sh
sun_install_units "$APP/deploy" "$APP" "$U"
# Salom keshi ESKI bot hali xizmat qilayotganda yoziladi (restartdan keyin birinchi qo'ng'iroq kutmasin)
sudo -u "$U" venv/bin/python sun_operator.py --make-greeting \
  || echo "  ⚠ Salom keshga yozilmadi — bot salomni jonli aytadi (~0,5 s kechroq). VOICELAB_API_KEY (yoki GOOGLE_API_KEY) ni tekshiring."
systemctl enable sun-operator >/dev/null
systemctl restart sun-operator
if grep -qiE '^DIALER_YOQIQ=(1|true|yes|ha)\s*$' .env; then
  systemctl enable sun-dialer >/dev/null && systemctl restart sun-dialer
  echo "  chiquvchi qo'ng'iroqlar: YOQIQ"
else
  systemctl disable --now sun-dialer >/dev/null 2>&1 || true
  echo "  chiquvchi qo'ng'iroqlar: o'chiq (.env da DIALER_YOQIQ=1 qilib, qayta ishga tushiring)"
fi
# WebSocket ko'prigi (PBX faqat wss ochiq bo'lsa): .env yoki sozlamalar.env da SIP_WSS=1
if grep -qhiE '^SIP_WSS=(1|true|yes|ha)\s*$' .env sozlamalar.env 2>/dev/null; then
  systemctl enable sun-wss >/dev/null && systemctl restart sun-wss
  echo "  WebSocket ko'prigi (sun-wss): YOQIQ"
else
  systemctl disable --now sun-wss >/dev/null 2>&1 || true
  echo "  WebSocket ko'prigi (sun-wss): o'chiq (SIP_WSS=1 qilsangiz yoqiladi)"
fi
echo "  timerlar: sun-health (har daqiqa), sun-watchdog (har daqiqa), sun-tozalash (kunlik), sun-backup (03:00)"
if grep -qhE '^VOICELAB_API_KEY=.+' .env 2>/dev/null; then
  sudo -u "$U" venv/bin/python sun_operator.py --tekshir \
    || echo "  ⚠ VoiceLab tekshiruvi o'tmadi — yuqoridagi ⛔ qatorlarni ko'ring (kalit ruxsatlari, balans)"
fi

echo "== 7/9 Asterisk"
systemctl enable asterisk >/dev/null
if [ "$SHARED" = 1 ] && systemctl is-active --quiet asterisk; then
  asterisk -rx "core reload" >/dev/null && echo "  qayta yuklandi (Adamari qo'ng'iroqlari uzilmaydi)"
  # modules.conf faqat restartda o'qiladi — umumiy serverda restart o'rniga keraksiz kanallarni hozir tushiramiz
  for m in chan_sip.so chan_iax2.so; do
    asterisk -rx "module unload $m" >/dev/null 2>&1 || true
  done
  sleep 4
else
  systemctl restart asterisk                   # alohida server: transport/PUBLIC_IP o'zgarishi ham qabul qilinsin
  sleep 6
fi
sudo -u "$U" test -w /var/spool/asterisk/outgoing || echo "  ⚠ sunop outgoing papkasiga yoza olmayapti"
if ! asterisk -rx "module show like audiosocket" 2>/dev/null | grep -qi audiosocket; then
  echo "  ⚠ AudioSocket moduli topilmadi — Asterisk 18+ kerak (Ubuntu 24.04 da bor)"
fi
asterisk -rx "pjsip show registrations" 2>/dev/null | grep -E "sun-(in|out)" || echo "  ⚠ sun-* registratsiyasi ko'rinmadi"

echo "== 8/9 Firewall"
SIP_HOSTS="$(venv/bin/python - <<'PY'
from dotenv import dotenv_values
e = {k: (v or "").strip() for k, v in dotenv_values(".env").items()}
print(" ".join(sorted({e[k].split(":")[0] for k in ("SIP_IN_SERVER", "SIP_OUT_SERVER") if e.get(k)})))
PY
)"
# Umumiy server: Adamari provayderi ham 5060 ga kira olsin (aks holda uning qo'ng'iroqlari to'xtaydi)
OTHER_HOSTS="$(grep -hoE '^[[:space:]]*(server_uri|contact)[[:space:]]*=[[:space:]]*sip:[^;:>@[:space:]]+' \
  /etc/asterisk/pjsip*.conf 2>/dev/null | sed -E 's/.*sip://' | sort -u | tr '\n' ' ' || true)"
DEADMAN=0
provider_ips() {
  local h
  for h in $SIP_HOSTS $OTHER_HOSTS; do
    getent ahostsv4 "$h" 2>/dev/null | awk '{print $1}'
  done | sort -u
}
if yes_ "$(envget SETUP_FIREWALL)"; then
  # "Dead-man": qoidalar SSH'ni yopib qo'ysa — 5 daqiqadan keyin ufw o'zi o'chadi
  systemctl stop sun-ufw-deadman.timer >/dev/null 2>&1 || true
  systemctl reset-failed sun-ufw-deadman.service >/dev/null 2>&1 || true
  systemd-run --quiet --unit=sun-ufw-deadman --on-active=5min "$(command -v ufw)" disable
  DEADMAN=1
  echo "  dead-man: 5 daqiqadan keyin 'ufw disable' (bekor qilish: systemctl stop sun-ufw-deadman.timer)"
  ufw default deny incoming >/dev/null
  ufw default allow outgoing >/dev/null
  ADMIN_IP="$(envget ADMIN_IP)"
  if [ -n "$ADMIN_IP" ]; then
    for ip in ${ADMIN_IP//,/ }; do
      ufw allow from "$ip" to any port 22 proto tcp >/dev/null && echo "  SSH ruxsat: $ip"
    done
  else
    ufw limit 22/tcp >/dev/null
    echo "  ⚠ ADMIN_IP bo'sh — SSH (22) hamma IP'dan ochiq (faqat urinishlar cheklangan). .env: ADMIN_IP=<sizning IP>"
  fi
  IPS="$(provider_ips)"
  if [ -n "$IPS" ]; then
    for ip in $IPS; do
      ufw allow from "$ip" to any port 5060 proto udp >/dev/null && echo "  SIP ruxsat: $ip"
    done
    echo "  ⚠ Provayder INVITE'ni boshqa IP'dan yuborishi mumkin — o'rnatgach kiruvchi qo'ng'iroq bilan sinang"
  else
    ufw allow 5060/udp >/dev/null
    echo "  ⚠ provayder IP topilmadi — 5060/udp hammaga ochiq qoldi"
  fi
  ufw allow 10000:20000/udp >/dev/null
  if ss -Hltn '( sport = :80 or sport = :443 )' 2>/dev/null | grep -q .; then
    ufw allow 80/tcp >/dev/null && ufw allow 443/tcp >/dev/null && echo "  80/443 ruxsat (veb-server bor)"
  fi
  ufw --force enable >/dev/null
  ufw status verbose | sed 's/^/    /'
elif ufw status 2>/dev/null | grep -q "Status: active"; then
  for ip in $(provider_ips); do
    ufw allow from "$ip" to any port 5060 proto udp >/dev/null && echo "  SIP ruxsat: $ip"
  done
  ufw allow 10000:20000/udp >/dev/null
else
  echo "  ufw o'chiq — tegilmadi (.env: SETUP_FIREWALL=1). Tashqi firewall'da ochiq bo'lsin: UDP 5060 (provayderdan), UDP 10000-20000"
fi

echo "== 9/9 SSH"
if yes_ "$(envget SSH_HARDEN)"; then
  KEYS=0
  [ -s /root/.ssh/authorized_keys ] && KEYS=1
  if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ]; then
    H="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
    [ -n "$H" ] && [ -s "$H/.ssh/authorized_keys" ] && KEYS=1
  fi
  if [ "$KEYS" = 1 ]; then
    install -d -m 755 /etc/ssh/sshd_config.d
    # 10- — cloud-init'ning 50-cloud-init.conf (PasswordAuthentication yes) dan oldin o'qilsin (birinchi qiymat yutadi)
    cat > /etc/ssh/sshd_config.d/10-sun.conf <<'EOF'
# SUN-HIGHTECH (deploy/sozla.sh, SSH_HARDEN=1): faqat kalit bilan kirish (POYDEVOR 11.2)
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin prohibit-password
EOF
    chmod 644 /etc/ssh/sshd_config.d/10-sun.conf
    if sshd -t 2>/dev/null; then
      systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || true
      echo "  SSH: parol bilan kirish o'chirildi (faqat kalit). Yangi terminalda kirib tekshiring!"
    else
      rm -f /etc/ssh/sshd_config.d/10-sun.conf
      echo "  ⚠ sshd -t xato berdi — SSH sozlamasi qo'llanmadi"
    fi
  else
    echo "  ⚠ SSH_HARDEN=1, lekin authorized_keys yo'q (root yoki ${SUDO_USER:-sudo foydalanuvchisi}) — parol o'chirilmadi"
  fi
else
  echo "  tegilmadi (.env: SSH_HARDEN=1 — faqat kalit bilan kirish)"
fi

# Dead-man'ni bekor qilish: ufw faol va hozirgi SSH ulanishlar (admin) ruxsat etilgan IP'lardan bo'lsa
if [ "$DEADMAN" = 1 ]; then
  PEERS="$(ss -Htn state established '( sport = :22 )' 2>/dev/null | awk '{print $NF}' | sed -E 's/:[0-9]+$//; s/^\[//; s/\]$//; s/^::ffff://' | sort -u | tr '\n' ' ' || true)"
  SSH_OK="$(venv/bin/python - "$(envget ADMIN_IP)" $PEERS <<'PY'
import ipaddress, sys
allowed = [a.strip() for a in sys.argv[1].split(",") if a.strip()]
peers = sys.argv[2:]
def ok(p):
    if not allowed:
        return True                                   # 22 hammaga ochiq (limit)
    try:
        ip = ipaddress.ip_address(p)
        return any(ip in ipaddress.ip_network(a, strict=False) for a in allowed)
    except ValueError:
        return False
print("1" if all(ok(p) for p in peers) else "0")
PY
)"
  if ufw status 2>/dev/null | grep -q "Status: active" && [ "$SSH_OK" = 1 ]; then
    systemctl stop sun-ufw-deadman.timer >/dev/null 2>&1 || true
    echo "  dead-man bekor qilindi: ufw faol, SSH ulanishingiz (${PEERS:-?}) ruxsat etilgan"
  else
    echo "  ⚠ dead-man QOLDI: hozirgi SSH ulanish (${PEERS:-?}) ADMIN_IP ga mos emas — 5 daqiqada ufw o'chadi."
    echo "    Yangi terminalda SSH bilan kira olsangiz:  systemctl stop sun-ufw-deadman.timer"
  fi
fi

cat <<EOF

Tayyor. Tekshirish:
  asterisk -rx "pjsip show registrations"   -> sun-in (va sun-out) "Registered" bo'lishi kerak
  journalctl -u sun-operator -f             -> bot logi (kiruvchi raqamga qo'ng'iroq qilib ko'ring)
  sudo -u $U $APP/venv/bin/python $APP/sun_health.py --dry-run         -> sog'liq tekshiruvi
  sudo -u $U $APP/venv/bin/python $APP/sun_health.py --sinov "salom"   -> Telegram'ga sinov xabari
  systemctl list-timers 'sun-*'             -> health, watchdog, tozalash, backup
  sudo -u $U $APP/venv/bin/python $APP/odoo_tekshir.py   -> Odoo ulanishi va bosqichlar
  sudo -u $U $APP/venv/bin/python $APP/sun_holat.py      -> bugungi qo'ng'iroqlar
EOF
