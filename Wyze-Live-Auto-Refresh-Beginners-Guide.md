# Getting Started with Wyze Live Auto Refresh

*A Windows 10 and 11 guide for people who have never used Python.*

Wyze Live Auto Refresh opens the Wyze Web Portal in Chrome and watches your camera tiles. It can retry a connection error or reload the page when a feed freezes. You can set it up and run it without editing any Python code.

## 1. Download and extract the project

On the project's GitHub page, click the green **Code** button, then **Download ZIP**. You can also use the ZIP supplied by the project author. In File Explorer, right-click the ZIP, choose **Extract All**, and open the extracted folder. If there is another folder inside, open it until you see these three files together:

- `WyzeLiveAutoRefresh.py` — the program
- `WyzeLiveAutoRefresh.example.json` — a starter settings file
- `requirements.txt` — the list of Python packages to install

If you can't see the endings of filenames, turn on **File name extensions** in File Explorer's **View** menu. In Windows 11, look under **View → Show**.

**Open PowerShell in this folder.** Click File Explorer's address bar, type `powershell`, and press **Enter**. This opens a command window in the folder containing the project. Run the commands in this guide in that window, one line at a time. Later, you'll use IDLE to open and run the program.

## 2. Install Python 3.12 and find where it lives

The project's packaged dependencies support Python through 3.12. Use **Python 3.12** for this guide, even if another Python version is already on your computer.

1. In PowerShell, try `py -3.12 --version`. If it prints `Python 3.12.x`, skip the installation.
2. Otherwise, get the **Python install manager** from the official Windows downloads page. Open the downloaded installer and follow its prompts. Then close PowerShell and reopen it from the project folder. [Python for Windows](https://www.python.org/downloads/windows/)
3. Run these commands. The second confirms that Windows can launch the version you installed.

```powershell
py install 3.12
py -3.12 --version
```

**Find the actual installation.** Run the following command. It displays the full path to the Python executable. Copy everything before the final `\python.exe` into File Explorer's address bar to open the installation folder.

```powershell
py -3.12 -c "import sys; print(sys.executable)"
```

If PowerShell doesn't recognize `py` after installation, reopen the window and try again. If you already had an older Python launcher and `py install 3.12` fails, try `pymanager install 3.12` after installing the manager. [Python installation on Windows](https://docs.python.org/3/using/windows.html)

## 3. Install the Python packages with pip

**pip** adds the packages that the program needs. Create a small Python environment just for this project, then use that environment's copy of Python to run pip.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -c "import cv2, numpy, pytesseract, selenium; print('Python packages are ready')"
```

The first command creates a folder named `.venv`. The second installs the packages listed in `requirements.txt`, including Selenium for Chrome automation, OpenCV and NumPy for image checks, and pytesseract for reading error text. The third verifies that Python can load them. If PowerShell says it can't find `requirements.txt`, reopen it from the extracted folder where that file is visible.

## 4. Install Chrome and Tesseract, then copy the settings

1. Install **Google Chrome** if it isn't already on the computer. [Download Chrome](https://www.google.com/chrome/)
2. Install **Tesseract OCR for Windows** with English language data. The Tesseract project links to the Windows installer maintained by UB Mannheim. The `pytesseract` package installed in Step 3 calls this separate Windows program. [Tesseract Windows installation instructions](https://tesseract-ocr.github.io/tessdoc/Installation.html#windows)
3. In the PowerShell window, run this command once to create your local settings file. If you already have a `WyzeLiveAutoRefresh.json`, use that file and skip the copy.

```powershell
Copy-Item WyzeLiveAutoRefresh.example.json WyzeLiveAutoRefresh.json
```

4. Right-click `WyzeLiveAutoRefresh.json` in File Explorer and open it in **Notepad**. Check these settings, then press **Ctrl+S** to save.

| Setting | What to check |
| --- | --- |
| `tesseract_path` | Points to `tesseract.exe`. The example uses `C:/Program Files/Tesseract-OCR/tesseract.exe`. If you installed it elsewhere, enter the actual path using forward slashes. |
| `profile_path` under `chrome` | A dedicated folder for the monitor's Chrome session. Keep the example path if your Windows account can write there, or create a **WyzeChromeProfile** folder in **Documents** and paste its full path here, using forward slashes. |
| `email` and `password` under `authentication` | Leave both as empty quotes. Sign in directly in the Chrome window that the monitor opens. |

When editing settings, keep the quotation marks and commas around the values. Keep the settings file beside the Python script.

## 5. Run the program in IDLE

**IDLE** is Python's built-in editor and shell. Launch it from the same environment where you installed the packages.

```powershell
.\.venv\Scripts\python.exe -m idlelib
```

1. In the **IDLE Shell** window, choose **File → Open**. Browse to the extracted project folder and open **WyzeLiveAutoRefresh.py**.
2. In the editor window that opens, choose **Run → Run Module**, or press **F5**. If your keyboard uses F5 for a hardware shortcut, use the menu.
3. Wait for the new Chrome window to open. Sign in to Wyze there and complete any verification prompt. Leave Chrome and IDLE open while the monitor runs. The IDLE Shell shows status messages.
4. To stop the monitor, click inside the **IDLE Shell** and press **Ctrl+C**. To run it again, return to the editor and choose **Run → Run Module**.

On future runs, open PowerShell in the same project folder and repeat only Step 5. [Python IDLE documentation](https://docs.python.org/3/library/idle.html)

## If something goes wrong

| What you see | What to check |
| --- | --- |
| `ModuleNotFoundError` for `cv2`, `selenium`, or another package | Repeat the pip and import commands in Step 3. Start IDLE with the exact command in Step 5 so it uses those packages. |
| `Configuration file not found` | Confirm that `WyzeLiveAutoRefresh.json` sits beside the script and that its name ends in `.json`. |
| `Invalid JSON configuration` | Review the last changes in Notepad. Use forward slashes in paths and check quotation marks and commas. |
| Tesseract can't be found | Check that the actual `tesseract.exe` file exists at the path in the settings. |
| Chrome says the profile is in use | Close any other Chrome windows using the monitor's profile and run the program again. |
| The monitor reports that some cameras aren't visible | Keep the camera tiles in view. Check the project's README for how to match the `grid` settings to your layout. |
