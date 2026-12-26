"""Manuels retenus, avec leur titre français et leur niveau de diffusion.

Les 23 manuels (Technical Orders de l'US Air Force) sont tous publics : « Distribution
Statement A ». Les niveaux « interne » et « restreint » sont des étiquettes de démonstration,
attribuées ici pour illustrer le contrôle d'accès documentaire.

Quatre documents du jeu d'origine sont écartés : TO_36-1-191 (380 Mo, véhicules terrestres),
TO_35-1-18 (107 Mo), TO_00-25-259 (892 pages) et TO_00-25-245_1.
"""

MANUALS: dict[str, tuple[str, str]] = {
    "AFD-091005-056": ("TO 00-25-172CL-2 : Liste de contrôle, service simultané des avions cargo", "public"),
    "AFD-091005-062": ("TO 00-25-232 : Tapis isolants pour haute tension", "public"),
    "AFD-100607-009": ("TO 35E1-2-13-1 : Installation d'entraînement incendie avion", "interne"),
    "TO_00-25-172": ("TO 00-25-172 : Service au sol des avions et mise à la terre", "public"),
    "TO_00-25-172CL-1": ("TO 00-25-172CL-1 : Liste de contrôle, avitaillement simultané", "public"),
    "TO_00-25-172CL-3": ("TO 00-25-172CL-3 : Liste de contrôle, avitaillement moteurs tournants", "public"),
    "TO_00-25-172CL-4": ("TO 00-25-172CL-4 : Liste de contrôle, service au sol", "public"),
    "TO_00-25-172CL-5": ("TO 00-25-172CL-5 : Liste de contrôle, avitaillement par véhicule R-12", "public"),
    "TO_00-25-203": ("TO 00-25-203 : Maîtrise de la contamination des installations", "public"),
    "TO_00-25-223": ("TO 00-25-223 : Systèmes et composants sous pression", "public"),
    "TO_00-25-234": ("TO 00-25-234 : Pratiques d'atelier pour l'équipement électrique", "public"),
    "TO_00-25-260": ("TO 00-25-260 : Marquage et suivi des équipements", "interne"),
    "TO_00-5-15": ("TO 00-5-15 : Ordres techniques à délai d'application (TCTO)", "restreint"),
    "TO_1-1-3": ("TO 1-1-3 : Inspection et réparation des réservoirs de carburant", "public"),
    "TO_1-1-686_1": ("TO 1-1-686 : Stockage et conservation des avions en milieu désertique", "interne"),
    "TO_1-1-691": ("TO 1-1-691 : Nettoyage et prévention de la corrosion", "public"),
    "TO_1-1-700": ("TO 1-1-700 : Corrosion des équipements de communication au sol", "public"),
    "TO_1-1-8": ("TO 1-1-8 : Application et retrait des revêtements", "public"),
    "TO_1-1A-9": ("TO 1-1A-9 : Métaux aéronautiques", "public"),
    "TO_32-1-101": ("TO 32-1-101 : Outils à main et instruments de mesure", "public"),
    "TO_32B14-3-1-101": ("TO 32B14-3-1-101 : Clés et indicateurs de couple", "public"),
    "TO_34-1-3": ("TO 34-1-3 : Inspection des machines d'atelier", "public"),
    "TO_35-1-3": ("TO 35-1-3 : Corrosion et peinture du matériel de servitude", "public"),
}
