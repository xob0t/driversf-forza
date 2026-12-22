"""Reproduce the original standalone RX-7 experiment through the FH4 importer."""

import sys

from dsfforza.build import fh4

if __name__ == "__main__":
    fh4.main(
        [
            "build",
            *sys.argv[1:],
            "--car",
            "MAZ_RX7_97",
            "--make",
            "Mazda",
            "--model",
            "RX-7",
            "--year",
            "1997",
            "--host",
            "278",
            "--tyre",
            "225",
            "50",
            "16",
            "--tyre-model",
            "c",
            "--speed-kmh",
            "180",
            "--tach-rpm",
            "9000",
        ]
    )
