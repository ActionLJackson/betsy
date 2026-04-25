#!/usr/bin/env python3
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
import time
import sys

# Set the path to the Chrome WebDriver executable
#webdriver_path = 'path/to/chromedriver'

# Create a new instance of the Chrome web driver
chrome_options = Options()
chrome_options.add_experimental_option("debuggerAddress", "127.0.0.1:9222")
driver = webdriver.Chrome(chrome_options=chrome_options)

# Open the website you want to log in to
driver.get('https://www.vsin.com/my-account/')

# Find the username and password input fields and enter your credentials
# username_input = driver.find_element_by_id('username')  # Change to the actual element ID or XPath
# password_input = driver.find_element_by_id('password')  # Change to the actual element ID or XPath

# username_input.send_keys('your_username')
# password_input.send_keys('your_password')

# # Find the login button and click it
# login_button = driver.find_element_by_id('login-button')  # Change to the actual element ID or XPath
# login_button.click()

# Wait for the login to complete, and then save the cookies

if sys.argv[1] == "wait":
    driver.get('https://www.vsin.com/my-account/login/')
    driver.implicitly_wait(100)  # Adjust the wait time as needed
    time.sleep(30)
elif sys.argv[1] == "new":
    print("saving cookies from existing browser session")
else:
    print("unknown argument")
    sys.exit(1)
cookies = driver.get_cookies()

# Save the cookies to a file for future use
with open('cookies.txt', 'w') as cookie_file:
    for cookie in cookies:
        cookie_file.write("{}={}\n".format(cookie['name'], cookie['value']))


# Close the browser
cookie_file.close()
driver.quit()
