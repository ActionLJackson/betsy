import os

def migrate():
    # Only iterate through .py and .sh files
    for root, dirs, files in os.walk('.'):
        if '.git' in dirs:
            dirs.remove('.git')
        if 'venv' in dirs:
            dirs.remove('venv')
            
        for file in files:
            if not file.endswith('.py') and not file.endswith('.sh'):
                continue
                
            if file in ['migrate.py', 'post_discord.py', 'post_slack.py']:
                continue
                
            path = os.path.join(root, file)
            with open(path, 'r', encoding='utf-8') as f:
                content = f.read()
                
            new_content = content
            new_content = new_content.replace('post_discord.py', 'post_slack.py')
            new_content = new_content.replace('discord-msg-id.txt', 'slack-msg-ts.txt')
            new_content = new_content.replace('get_discord_message_id', 'get_slack_message_ts')
            new_content = new_content.replace('discord_msg_id', 'slack_msg_ts')
            
            if new_content != content:
                print(f"Updating {path}")
                with open(path, 'w', encoding='utf-8') as f:
                    f.write(new_content)

if __name__ == '__main__':
    migrate()
