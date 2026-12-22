#latest python image
FROM python:3.11
LABEL authors="devclef"

#run do magic in the cotainer without updating db
ENV PYTHONUNBUFFERED 1
#copy energy_automation folder to the container
COPY ./energy_automation /energy_automation
#install requirements
COPY ./requirements.txt /requirements.txt
#upgrade pip
RUN pip install --upgrade pip
#install requirements
RUN pip install -r /requirements.txt
#change directory to energy_automation
WORKDIR /
COPY ./main.py /main.py
#run doMagic with parameter dry run
CMD ["python", "main.py"]
