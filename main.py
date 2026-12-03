from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.lib.colors import HexColor
from pdfrw import PdfReader
from pdfrw.buildxobj import pagexobj
from pdfrw.toreportlab import makerl
from dotenv import load_dotenv
from openrouter import OpenRouter
from scrape import scrape_page

import csv
import os
import json 

load_dotenv() 
API_KEY = os.environ.get("API_KEY")


 
#grab data from csv file 
file = open("alliance_data.csv", "r")

reader = csv.reader(file)
data_obj = list(reader)
row = data_obj[46]
print(row[1])

disease_name = row[1]
member_org = row[0]

file.close()


#getting page from partner org

url = row[3]
org_data = scrape_page(url)


#ai processing
example_output={
  "Title": "Hope Drives Discovery\nAdrenoleukodystrophy (ALD)",
  "What_is": "Adrenoleukodystrophy (ALD) is a rare, genetic disorder that progressively damages the adrenal glands, spinal cord, and the white matter (myelin) of the nervous system. As a complex and life-altering disease, it demands focused attention and coordinated care across the medical and scientific communities. ALD Connect defines the disease as one affecting approximately 1 in 15,000 people worldwide, causing a range of neurological and physical symptoms. It requires urgent research and patient support to transform care.",
  "Prevalence_and_Incidence": "- Global prevalence: approximately 1 in 15,000 people worldwide (ALD Connect).\n- Incidence: Most commonly affects males (X-linked), roughly 1 in 11,000 to 1 in 18,000 male births.\n- Distribution: Occurs across all races and ethnicities globally.\n- Heterogeneity: Presents in multiple forms; childhood cerebral is most severe, while others include adrenomyeloneuropathy (AMN) and isolated adrenal insufficiency.\n- Screening: Newborn screening is now mandated in many U.S. states to detect elevated VLCFA levels early.",
  "Symptoms_and_Progression": "- Childhood cerebral ALD: Behavioral changes, vision and hearing loss, swallowing difficulties, walking problems, and seizures. Rapid progression often leads to severe disability.\n- Adrenomyeloneuropathy (AMN): Progressive weakness, stiffness, and urinary problems in adulthood.\n- Adrenal Insufficiency: Fatigue, weight loss, hyperpigmentation (skin darkening).\n- Female Carriers: May experience mild AMN-like symptoms later in life.\nNatural history varies widely; early detection via screening is critical to preserving function before irreversible neurological decline occurs.",
  "Causes_and_Mechanism": "- Cause: Mutations in the ABCD1 gene located on the X chromosome.\n- Mechanism: Defects prevent very long-chain fatty acids (VLCFAs) from entering peroxisomes for breakdown.\n- Accumulation: VLCFAs build up in the brain's myelin sheath and adrenal cortex, causing inflammation and cell death.\n- Inheritance: X-linked recessive; males are primarily affected, while females are carriers.\n- Heterogeneity: Phenotypic variability depends on mutation type and residual enzyme function.",
  "Treatment_Options": "- Hormone Replacement: Cortisol and fludrocortisone for adrenal insufficiency (Addison's disease) for life.\n- Hematopoietic Stem Cell Transplant (HSCT): The standard care for early-stage cerebral ALD to halt progression if performed before severe symptoms.\n- Dietary Therapy: Lorenzo's Oil may stabilize VLCFA levels in asymptomatic patients.\n- Supportive Care: Physical, occupational, and speech therapy to maintain quality of life.\n- Early intervention significantly improves outcomes; genetic counseling is recommended for families.",
  "Diagnostic_Biomarkers": "- Plasma VLCFA Levels: Elevated C26:0 and C26:0/C22:0 ratio is the primary biochemical biomarker.\n- Genetic Testing: Sequencing of the ABCD1 gene confirms diagnosis.\n- MRI Brain/Spine: Detects demyelination in cerebral ALD; T2 hyperintensities in the posterior brain.\n- Newborn Screening: Heel-prick tests for VLCFA levels to enable early diagnosis.\n- Adrenal Function Tests: ACTH stimulation tests evaluate adrenal insufficiency.\nThese tools allow for timely classification and treatment planning.",
  "Treatment_and_Modern_Advances": "- Approved Gene Therapies: Elivaldogene autotemcel (Skysona, FDA/EMA) and atidarsagene autotemcel (Libmeldy, EMA) target cerebral ALD.\n- Clinical Trials & Registries: Ongoing studies track natural history via registries like ALD-NATS.\n- ALD Connect Pathway to a Cure: Maps research progress toward stopping disease progression and restoring function.\n- Annual Meeting: World's largest ALD-specific conference (November 6–7, 2026, Salt Lake City).\nParticipation in trials accelerates the translation of breakthroughs into clinical care.",
  "About_the_Patient_Alliance_Member_Org": "ALD Connect is a non-profit organization that unites patients, families, physicians, scientists, advocates, and industry professionals. Their mission is to improve the health outcomes of individuals affected by adrenoleukodystrophy. By empowering patients, raising awareness, and accelerating the translation of scientific breakthroughs into better clinical care, they aim to revolutionize care. Recent impact includes an $800k grant from Chan Zuckerberg Initiative, 57 patient/family support grants funded, and 15 emerging investigators. They host the world's largest ALD-specific Annual Meeting (November 6–7, 2026, Salt Lake City) and offer comprehensive resources including financial assistance and emotional support."
}

client = OpenRouter(
    api_key=API_KEY,
    server_url="https://ai.hackclub.com/proxy/v1",
)

response = client.chat.send(
    model="apodex/apodex-1.1-mini:free",
    messages=[
        {   "role" : "system", "content": "You are a helpful assistant that generates a 1-page flier about a rare disease using credible sources of information. Return only the JSON data and do not include any other text or commentary." },
        { "role": "user", "content": f""""
        
        The task is to create a 1-page flier about the rare disease {disease_name} using all credible sources of the disease information 
        including its global prevalence, incidence, distribution, heterogeneity, causes, symptoms, diagnostic biomarkers or tests, available 
        treatment options, FDA or EMA approved orphan drugs, patient registries, natural history studies, and clinical trials. 
        The flier should also include information about the {member_org}, you can find their scraped website below.
        
        Instead of generating a flier, please provide the as text in sections and send them as JSON data with the following keys with no extra keys and no subsections: 
        
        "Title", "What_is","Prevalence_and_Incidence", "Symptoms_and_Progression", "Causes_and_Mechanism", "Treatment_Options", 
        "Diagnostic_Biomarkers", "Treatment_and_Modern_Advances", "About_the_Patient_Alliance_Member_Org".
        
        The title section should include an inspirational phrase that relates to the disease , while still remaining sensitive and appropriate. 1The title should be followed by newline and the diasese name.
        Each section (apart from the title) should be a string of text with a maximum of 200 words in either bullet points or paragraphs. There should be a healthy mix of both. 
        Please use the following scraped website data to generate the flier: {org_data}
             
        """},
        {"role":"assistant", "content": f"{{{example_output}}}"} ],stream=False,)

output = response.choices[0].message.content

output = json.loads(output)

print(output)






#handle pdf generation 

cm_to_pts =  lambda cm: cm * 28.3465

outfile = f"{disease_name}.pdf"

template = PdfReader("template_A4.pdf", decompress=False).pages[0]
template_obj = pagexobj(template)

media_box = [float(value) for value in template.MediaBox]
template_width = media_box[2] - media_box[0]
template_height = media_box[3] - media_box[1]
canvas = Canvas(outfile, pagesize=(template_width, template_height))

xobj_name = makerl(canvas, template_obj)
canvas.doForm(xobj_name)

def draw_wrapped_text(canvas, text, x, y, width, height, font_size=10.5, leading=12):
    """Draw wrapped text inside a bubble, clipping it to the available height."""
    canvas.setFillColor(HexColor("#164E63"))
    font_name = "Helvetica-Bold"
    canvas.setFont(font_name, font_size)
    lines = []
    for paragraph in str(text).splitlines():
        words = paragraph.split()
        if not words:
            lines.append("")
            continue

        line = ""
        for word in words:
            candidate = f"{line} {word}".strip()
            if stringWidth(candidate, font_name, font_size) <= width:
                line = candidate
            else:
                if line:
                    lines.append(line)
                line = word
        if line:
            lines.append(line)

    max_lines = max(0, int(height // leading))
    for index, line in enumerate(lines[:max_lines]):
        canvas.drawString(x, y - index * leading, line)


def draw_centered_lines(canvas, text, x, y, font_size=25, leading=28):
    canvas.setFillColor(HexColor("#164E63"))
    canvas.setFont("Helvetica-Bold", font_size)
    for index, line in enumerate(str(text).splitlines()):
        canvas.drawCentredString(x, y - index * leading, line)


# The new template has two columns and four rounded bubbles. Coordinates are
# in PDF points, measured from the lower-left corner of the 768x1152 page.
content_x = 42
content_width = 300
right_content_x = 402
body_top = 985
body_height = 135
section_layout = {
    "What_is": (body_top, content_x),
    "Prevalence_and_Incidence": (body_top, right_content_x),
    "Symptoms_and_Progression": (body_top - 235, content_x),
    "Causes_and_Mechanism": (body_top - 235, right_content_x),
    "Treatment_Options": (body_top - 470, content_x),
    "Diagnostic_Biomarkers": (body_top - 470, right_content_x),
    "Treatment_and_Modern_Advances": (body_top - 705, content_x),
    "About_the_Patient_Alliance_Member_Org": (body_top - 705, right_content_x),
}

# Header fields. The title uses bold teal type and sits fully within the
# gradient header instead of overlapping the first row of bubbles.
draw_centered_lines(canvas, output["Title"], 384, 1100)

for key, (top_y, x) in section_layout.items():
    draw_wrapped_text(
        canvas,
        output[key],
        x,
        top_y,
        content_width,
        body_height,
    )

canvas.save()
