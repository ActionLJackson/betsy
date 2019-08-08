from subprocess import call
call(["python", "drop_data.py"])
call(["python", "get_action.py", "mlb", "nfl"])
call(["python", "monitor_sides_action.py", "mlb"])
call(["python", "monitor_sides_action.py", "nfl"])
call(["python", "monitor_sides.py"])
call(["python", "drop_data.py"])
call(["python", "monitor_totals_action.py", "mlb"])
call(["python", "monitor_totals_action.py", "nfl"])
call(["python", "monitor_totals.py"]