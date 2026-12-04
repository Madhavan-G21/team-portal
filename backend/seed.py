import argparse
from main import seed
p=argparse.ArgumentParser(); p.add_argument('--reset-codes',action='store_true'); seed(p.parse_args().reset_codes)
print('Six members ready.')
