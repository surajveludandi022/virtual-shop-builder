#!/usr/bin/env bash
set -e
pip install -r backend/requirements.txt
echo "Starting Virtual Shop Builder on http://127.0.0.1:5000/"
echo "Demo login: owner@burgerhouse.com / burger123"
python backend/app.py
