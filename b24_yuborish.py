"""BIOLIFE: AI operator buyurtmalari → BioLife24 paneli «Yangi zakaz» — biolife-zakaz.service. Batafsil: sunop/b24.py.

  python b24_yuborish.py           # doimiy sikl (servis)
  python b24_yuborish.py --bir     # bir marta o'tib chiqish
  python b24_yuborish.py --holat   # oxirgi 20 ta yozuv
"""

import sys

from sunop import b24

if __name__ == "__main__":
    sys.exit(b24.main(sys.argv[1:]))
