from subprocess import call
call(["python", "drop_data.py"])
call(["python", "get_action_login.py", "mlb", "nba"])
#call(["python", "monitor_totals.py"])
call(["python", "monitor_sides_action.py", "mlb"])
call(["python", "monitor_sides_action.py", "nba"])
call(["python", "monitor_sides.py"])
