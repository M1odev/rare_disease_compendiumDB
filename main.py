from reportlab.pdfgen.canvas import Canvas
from pdfrw import PdfReader
from pdfrw.buildxobj import pagexobj
from pdfrw.toreportlab import makerl
from dotenv import load_dotenv


from openrouter import OpenRouter

import csv
import os
#pleasework

load_dotenv() 

API_KEY = os.environ.get("API_KEY")
 
#grab data from csv file 
file = open("alliance_data.csv", "r")

reader = csv.reader(file)
data_obj = list(reader)
print(data_obj[4][1])

Disease_name = data_obj[4][1]

file.close()


#ai processing

client = OpenRouter(
    api_key=API_KEY,
    server_url="https://ai.hackclub.com/proxy/v1",
)

response = client.chat.send(
    model="openai/gpt-6.1-sol-pro",
    messages=[
        {"role": "user", "content": f"In under a paragraph, explain the disease called {Disease_name} in simple terms for a 'what is it' section in an information flyer." }
    ],
    stream=False,
)

output = response.choices[0].message.content

print(output)



#handle pdf generation 

cm_to_pts =  lambda cm: cm * 28.3465

outfile = f"{Disease_name}.pdf"

template = PdfReader("template_A4.pdf", decompress=False).pages[0]
template_obj = pagexobj(template)

canvas = Canvas(outfile)

xobj_name = makerl(canvas, template_obj)
canvas.doForm(xobj_name)

x_start = cm_to_pts(4.2)
y_start = cm_to_pts(27.9-9.19)

canvas.drawString(x_start, y_start, output)

canvas.save()
