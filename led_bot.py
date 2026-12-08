"""BIOLIFE: kompaniyalar ro'yxati boti (@Biolifeled_bot) — biolife-ledbot.service. Batafsil: sunop/ledbot.py.

  python led_bot.py              # Telegram bilan ishlash (servis)
  python led_bot.py --holat      # bugungi hisobot (konsolga)
  python led_bot.py --import F   # Excel/CSV faylni bazaga (Telegram'siz)
"""

import os
import sys

from sunop import ledbot


def main():
    if "--holat" in sys.argv:
        print(ledbot.hisobot_matn(ledbot.hisobot(), ledbot._get("ertangi_soha")))
        for s, yangi, jami in ledbot.sohalar():
            print(f"  {s}: {yangi} yangi / {jami} jami")
        return
    if "--import" in sys.argv:
        path = sys.argv[sys.argv.index("--import") + 1]
        with open(path, "rb") as f:
            items = ledbot.parse_rows(ledbot.read_file(path, f.read()),
                                      soha_default=os.path.splitext(os.path.basename(path))[0])
        print(ledbot.import_rows(items, os.path.basename(path)))
        return
    ledbot.LedBot().run_forever()


if __name__ == "__main__":
    main()
