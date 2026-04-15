nano errors.txt
git checkout -b error_send
git add errors.txt
git commit -m "send err"
git push -f origin error_send
git checkout master
git branch -D error_send
