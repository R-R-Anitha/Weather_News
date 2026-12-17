# Weather Agent – AI-Powered Weather Assistant

## Overview

Weather Agent is an AI-powered Python application that provides weather information and forecasts using external weather data and Groq's Large Language Model (LLM).

It can retrieve weather information, process the data using AI, and deliver weather updates through email using Gmail SMTP.

The project demonstrates the integration of AI, APIs, Python automation, and email notifications in a single application.

## Features

- **Weather Information:** Retrieves weather data using a weather data source.
- **AI-Powered Responses:** Uses Groq LLM to process and generate natural-language weather summaries.
- **Email Notifications:** Sends weather updates through Gmail SMTP.
- **Automated Workflow:** Combines weather retrieval, AI processing, and email delivery.
- **Environment Configuration:** Uses a `.env` file to securely manage API keys and credentials.

## Technologies Used

| Technology | Purpose |
|---|---|
| Python | Core programming language |
| Groq API | AI-powered text generation |
| LLM | Weather summary generation |
| Weather API | Weather data retrieval |
| Gmail SMTP | Email notifications |
| python-dotenv | Environment variable management |

## Project Structure

```text
DAY-8/
│
├── weather_agent.py       # Main application
├── .env                   # Private API keys and credentials
├── .env.example           # Environment configuration template
├── .gitignore             # Excludes private and unnecessary files
├── README.md              # Project documentation
└── .venv/                 # Python virtual environment
```

## Requirements

- Python 3.10 or later
- Groq API key
- Gmail account
- Gmail App Password
- Internet connection

## Installation and Setup

### 1. Clone the Repository

```bash
git clone YOUR_GITHUB_REPOSITORY_URL
cd DAY-8
```

### 2. Create a Virtual Environment

```bash
python -m venv .venv
```

### 3. Activate the Virtual Environment

For Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

### 4. Install Dependencies

```bash
pip install -r requirements.txt
```

### 5. Configure Environment Variables

Copy the example environment file:

```powershell
Copy-Item .env.example .env
```

Open `.env` and configure your credentials:

```env
GROQ_API_KEY=your_groq_api_key
GROQ_MODEL=llama-3.3-70b-versatile

GMAIL_SENDER_EMAIL=your_email@gmail.com
GMAIL_APP_PASSWORD=your_gmail_app_password

GMAIL_RECEIVER_EMAILS=recipient@example.com
```

Replace the placeholder values with your actual credentials.

**Important:** Never upload your `.env` file or expose your API keys and Gmail App Password on GitHub.

### 6. Run the Application

```powershell
.\.venv\Scripts\python.exe weather_agent.py
```

## How It Works

1. The application retrieves weather information from its configured weather data source.
2. The retrieved information is processed and passed to the Groq LLM.
3. The AI generates a readable weather summary.
4. The application prepares an email containing the weather information.
5. Gmail SMTP sends the generated weather update to the configured recipient.

## Security

The project uses environment variables to protect sensitive credentials.

The following files and folders should not be committed to GitHub:

```gitignore
.env
.venv/
__pycache__/
*.pyc
```

## Learning Outcomes

Through this project, the following concepts are explored:

- Working with external APIs
- Integrating Large Language Models (LLMs)
- Using Groq API for AI-powered applications
- Managing environment variables
- Sending emails using SMTP
- Building automated Python workflows

## Future Enhancements

- Add a user-friendly web interface using Streamlit.
- Support multiple city weather forecasts.
- Add scheduled email notifications.
- Include extended weather forecast reports.
- Improve email templates and HTML styling.

## Author

**Anitha**

Computer Science and Engineering Student

## License

This project is intended for educational and learning purposes.
