try:
            call(["./mdconvert.py"], stderr=subprocess.STDOUT)
            #call(["gcloud", "storage", "rsync", "./todays_splits", "gs://betsy-gpt-data/todays_splits", "--recursive"], stderr=subprocess.STDOUT)   
            #call(["./upload_splits_to_drive.py"])
        except Exception as e:
            print(("gcloud storage cp failed:", e))
            try:
                call(["./copy_todays_files.py"], stderr=subprocess.STDOUT)
            except Exception as e:
                print(("copy_todays_files.py failed:", e))