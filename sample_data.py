"""Generate a new demo CSV. Existing files are always preserved."""
from datetime import date
from pathlib import Path

NAMES = (
    "Ananya Reddy", "Vihaan Kumar", "Meera Rao", "Aarav Raju", "Saanvi Devi",
    "Arjun Naidu", "Diya Sharma", "Sai Kiran", "Anika Das", "Ishaan Gupta",
    "Kavya Reddy", "Rehan Ali", "Pranav Rao", "Nitya Rani", "Dhruv Anand",
    "Aditi Nair", "Krish Varma", "Sara Khan", "Riya Jain", "Harsha Teja",
    "Anvi Shah", "Charan Reddy", "Siri Lakshmi", "Rohan Roy", "Tanvi Iyer",
    "Yash Patel", "Sahana Rao", "Suraj Kumar", "Keerthi Devi", "Nikhil Raj",
)


def demo_rows():
    for i, name in enumerate(NAMES):
        grade, roll = divmod(i, 3)
        fee = 18000 + grade * 1200
        paid = (fee, fee // 2, 0)[roll]
        sections = ("A","B","C") if grade % 2 else ("A","A","B")
        section = sections[roll]
        parent = ("Lakshmi","Suresh","Padma","Ramesh","Anitha")[i % 5] + " " + name.split()[-1]
        yield dict(student_id=f"AV{i+1:03}", name=name, grade=str(grade+1),
                   section=section, roll=str(sections[:roll+1].count(section)), parent=parent,
                   phone=str(9000001000+i), remarks="", opening_term2=str(max(0,paid-fee//2)), total_fee=str(fee), opening_paid=str(paid),
                   opening_date=date.today().isoformat() if paid else "",
                   payments="[]", archived="0")


if __name__ == "__main__":
    from database import LocalCSV
    path = Path(__file__).with_name("students_data.csv")
    created = LocalCSV(path).initialize()
    print("Created 30 demo records." if created else "Existing CSV preserved.")

