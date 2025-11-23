import subprocess

cron_line = "5 * * * * source /Users/joe/rs.sh"

def get_current_crontab():
    try:
        proc = subprocess.Popen(['crontab', '-l'], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, err = proc.communicate()
        if proc.returncode == 0:
            return out.splitlines()
        else:
            # No crontab for user
            return []
    except Exception as e:
        print("Error reading crontab: {}".format(e))
        return []

def write_crontab(lines):
    crontab_content = '\n'.join(lines) + '\n'
    try:
        proc = subprocess.Popen(['crontab', '-'], stdin=subprocess.PIPE)
        proc.communicate(input=crontab_content)
    except Exception as e:
        print("Error writing crontab: {}".format(e))

def main():
    lines = get_current_crontab()
    if cron_line not in lines:
        lines.append(cron_line)
        write_crontab(lines)
        print("Cron job added.")
    else:
        print("Cron job already exists.")

if __name__ == "__main__":
    main()
