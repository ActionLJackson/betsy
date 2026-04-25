#!/usr/bin/env python3
import gzip
import os
import sys

for path, dir, files in os.walk(sys.argv[1]):
    for file in files:
        print(('The {} is being converted to gz...'.format(file)))
        try:
            f_file = path+ '/' + file
            print(("opening,", f_file))
            print(("outputing,", f_file + '.gz'))
            f_in = open(f_file)
            f_out = gzip.open(f_file + '.gz', 'wb')
            f_out.writelines(f_in)
            f_out.close()
            f_in.close()
            print(("removing file", file))
            os.remove(f_file)
        except Exception as e:
            print(e)

