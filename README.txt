Gill Dairy & Sweets with Firebase (PowerShell, inside this folder)

1. Firebase console > Firestore Database > create the database if there isn't one.
2. Keep the service account key .json in Downloads (never inside this folder).
   Elsewhere? $env:FIREBASE_KEY="C:\full\path\key.json"
3. Copy your images into the site folder.
4. pip install -r requirements.txt
5. $env:SECRET_KEY="any-long-random-text"
6. python backend.py make-admin admin@gill.com Admin1234   (choose your own)
7. python backend.py seed
8. python backend.py      then open http://localhost:5004

Next time: steps 5 and 8 only.
