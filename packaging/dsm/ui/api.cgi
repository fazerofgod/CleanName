#!/var/packages/CleanName/target/python/bin/python3 -I
import sys

sys.path.insert(0, "/var/packages/CleanName/target/lib")

from cleanname.dsm.cgi import main  # noqa: E402

main()
