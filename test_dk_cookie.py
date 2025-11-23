from selenium import webdriver
import time

# Set the path to the Chrome WebDriver executable
#webdriver_path = 'path/to/chromedriver'

# Create a new instance of the Chrome web driver
driver = webdriver.Chrome()

# Open the website you want to log in to
driver.get('https://www.vsin.com/my-account/login/')

# Find the username and password input fields and enter your credentials
# username_input = driver.find_element_by_id('username')  # Change to the actual element ID or XPath
# password_input = driver.find_element_by_id('password')  # Change to the actual element ID or XPath

# username_input.send_keys('your_username')
# password_input.send_keys('your_password')

# # Find the login button and click it
# login_button = driver.find_element_by_id('login-button')  # Change to the actual element ID or XPath
# login_button.click()

# Wait for the login to complete, and then save the cookies
#driver.implicitly_wait(100)  # Adjust the wait time as needed
time.sleep(30)
cookies = driver.get_cookies()

# Save the cookies to a file for future use
with open('cookies.txt', 'w', encoding='utf-8') as cookie_file:
    for cookie in cookies:
        cookie_file.write(f"{cookie['name']}={cookie['value']}\n")

# Close the browser
driver.quit()
