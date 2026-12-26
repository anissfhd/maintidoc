# Évaluation

Les réglages ont été faits sur 118 questions d'entraînement. Les chiffres ci-dessous viennent de manuels de test
distincts, sauf mention contraire. Les rapports complets sont dans `data/evaluation/`.

## Recherche

112 questions ViDoRe, posées en français, parmi 23 manuels et 10 661 passages.

| Configuration | Recall@5 | nDCG@5 | MRR@10 | Une bonne page dans les 5 premières | Temps |
|---|---|---|---|---|---|
| Sans traduction : dense + BM25 | 0,181 | 0,183 | 0,240 | 35 % | 0,3 s |
| Traduite : dense seule | 0,250 | 0,283 | 0,394 | 51 % | 0,2 s |
| Traduite : BM25 seule | 0,304 | 0,338 | 0,426 | 53 % | 0,2 s |
| Traduite : dense + BM25 | 0,302 | 0,326 | 0,415 | 55 % | 0,3 s |
| Traduite : dense + BM25 + visuel | 0,302 | 0,326 | 0,414 | 55 % | 0,4 s |
| **Traduite : + reranker d'origine (en service)** | **0,333** | **0,377** | **0,479** | **59 %** | 3,0 s |
| Traduite : + reranker adapté avec LoRA | 0,337 | 0,384 | 0,493 | 61 % | 5,0 s |

La traduction ajoute une à trois secondes, non comptées dans le tableau.

### Ce qui compte vraiment

Écart de MRR@10, avec un intervalle à 95 % calculé par rééchantillonnage des questions :

| Changement | Écart | Intervalle | Conclusion |
|---|---|---|---|
| Traduire la question | +0,175 | +0,116 à +0,236 | gain net |
| Ajouter le reranker | +0,064 | +0,019 à +0,110 | gain net |
| Adapter le reranker avec LoRA | +0,014 | −0,020 à +0,049 | non démontré |
| Ajouter les figures, pour une question en texte | −0,001 | −0,003 à 0,000 | aucun effet |

### Lire ces chiffres avec prudence

- Le Recall@5 est bas en partie parce qu'une question a souvent beaucoup de pages pertinentes. Cinq pages ne peuvent
  pas toutes les contenir.
- Les questions françaises du jeu sont elles-mêmes traduites de l'anglais. La traduction inverse est donc peut-être
  un peu plus facile que pour des questions écrites directement en français.

### Où la recherche échoue

38 questions sur 112 n'ont aucune bonne page dans les dix premières. Deux familles dominent :

- les questions très générales, par exemple « Comment les opérations de ravitaillement s'adaptent-elles aux différents
  avions ? », auxquelles des dizaines de pages répondent un peu ;
- les listes de contrôle TO 00-25-172CL, presque identiques entre elles : la page trouvée vient souvent du manuel voisin.

Les questions précises et les tableaux marchent mieux : MRR@10 de 0,672 sur les 16 questions portant sur un tableau.

## Photos

150 figures tirées au hasard ont été dégradées par un script comme le ferait un téléphone : cadrage serré, rotation,
flou, éclairage faible, compression. L'index contient 780 figures.

| Mesure, 150 photos | Bonne page première | Bonne page dans les cinq premières |
|---|---|---|
| Index visuel seul | 66 % | 84 % |
| Recherche complète, avec une question générique | 27 % | **79 %** |

La seconde ligne est celle que voit l'utilisateur. Elle a révélé un défaut : avec le poids d'origine, le texte de la
question écrasait la photo et la bonne page n'arrivait dans les cinq premières que pour 7,5 % des 40 photos de réglage.
Le poids de l'image est passé de 1 à 4. Le rang 1 reste faible, car une question vague laisse le reranker préférer une
autre page. En usage réel, une description produite par le modèle s'ajoute à la requête ; son effet n'est pas mesuré.
Ce test ne remplace pas de vraies photos d'atelier.

## Adaptation du reranker (LoRA)

- Projet séparé `finetuning`, 323 exemples JSONL issus des manuels d'entraînement.
- Rang 16, alpha 32 : 590 593 paramètres appris sur 118 millions, soit 0,5 %.
- 59 minutes sur processeur, trois époques.

| Époque | MRR de validation | Perte de validation |
|---|---|---|
| 0 | 0,510 | 2,853 |
| 1 | 0,543 | 2,009 |
| 2 | 0,558 | 1,804 |
| 3 | 0,563 | 1,749 |

La validation progresse, mais elle ne compte que 18 questions. Sur le test, le gain n'est pas démontré, et le modèle
exporté est 1,7 fois plus lent. **Le reranker d'origine reste donc en service.** Pour essayer l'autre, ajoutez
`MAINTIDOC_RERANKER=reranker_adapte` dans `.env`.

## Garde-fou contre l'injection

116 textes de la partie test de deepset/prompt-injections :

| Configuration | Attaques arrêtées | Précision | Fausses alertes |
|---|---|---|---|
| Règles seules | 11,7 % | 100 % | 0 % |
| Règles et classifieur | 83,3 % | 98,0 % | 1,8 % |

Aucune des 230 questions de maintenance n'est bloquée à tort. Une attaque sur six passe encore : les autres défenses
(pas d'outil d'écriture, jeton signé, filtre de droits) ne dépendent pas de ce garde-fou.

## Contrôle des citations

Trois contrôles se suivent : la citation existe, les valeurs figurent dans la page, le sens correspond. Le dernier
utilise le reranker. Mesuré sur 60 phrases de test, face à d'autres pages du même manuel, il garde 85 % des phrases
exactes et retire 62 % des phrases mal attribuées (AUC 0,85). Le seuil de 0,1 a été choisi sur l'entraînement, en
préférant perdre une phrase juste plutôt que montrer une phrase sans appui. C'est un filet, pas une preuve : la page
reste affichée pour que la personne vérifie.

## Seuil d'abstention

Le seuil de 0,05 garde 87 % des questions d'entraînement qui ont une réponse. Quand le manuel concerné est retiré,
48 % des questions sont alors écartées ; les autres trouvent des pages proches dans les manuels restants.

## Réponses complètes

24 questions de test, en deux échantillons réguliers sans question commune, avec `qwen3-vl:2b-instruct` sur processeur.

| Mesure | Échantillon A | Échantillon B | Total |
|---|---|---|---|
| Réponses justes | 4 | 2 | **6 sur 24** |
| Partielles ou trop générales | 3 | 4 | 7 sur 24 |
| Sans réponse à la question | 4 | 5 | 9 sur 24 |
| Fausses, dans la version anglaise | 1 | 1 | 2 sur 24 |
| Une page de référence est citée | 7 | 4 | 11 sur 24 |

Le temps médian est de 48 secondes. Une version antérieure, mesurée sur les mêmes questions, avait donné 8 réponses
justes, 9 partielles, 6 sans réponse et 1 fausse. Avec 24 questions, cet écart ne permet pas de les départager. Le
tableau décrit la version livrée, et non la meilleure des deux mesures.

Le jugement a été fait par Claude, qui a comparé chaque version anglaise à la réponse de référence. Il est noté
question par question dans `data/evaluation/reponses_echantillon_a.json` et `reponses_echantillon_b.json`.
**Relisez-le avant de le présenter** : 24 questions donnent un ordre de grandeur, pas une performance établie.

Les questions précises réussissent le mieux (rinçage à 8 GPM et 25 PSI, eau à chauffer sous 40 °F, réservoirs du S-3).
Les questions de synthèse restent vagues ou partent hors sujet. Les deux réponses fausses portent sur la fermeture de
soupapes et l'ouverture des portes d'abri : le modèle a relié des phrases sans rapport, et le contrôle de sens ne l'a
pas vu. **La page affichée reste donc la seule référence.** C'est la limite d'un modèle de 2 milliards de paramètres ;
un modèle plus grand se choisit dans `.env`, mais il n'a pas été mesuré.

### Ce que la première version a appris

La première version rédigeait directement en français. Sa lecture a montré quatre défauts, corrigés depuis :

| Défaut constaté | Correction |
|---|---|
| Des phrases sans source au milieu de phrases citées | Toute phrase sans citation est supprimée |
| « [1] », « [2] » utilisés comme numéros de liste | Un numéro en début de ligne ne compte plus comme source |
| Français maladroit et contresens | Rédaction et contrôle en anglais, puis traduction avec glossaire |
| « La moitié » traduit par « un tiers », « nez » par « queue » | Une phrase dont un chiffre, une fraction, une négation, une position ou une référence change reste en anglais |

La similarité entre réponse et référence valait 0,92 en moyenne, y compris pour une réponse fausse. Cette mesure ne
distingue rien : elle a été abandonnée.

La lecture des réponses a aussi fait ajouter des contrôles :

- une phrase tirée de la page d'un autre appareil, ou une valeur citée sans son exception (« sauf si… »), est retirée ;
- les preuves faibles (moins de 20 % du meilleur score) restent affichées, mais ne sont plus transmises au modèle ;
- la traduction surveille les contraires et les fluides : « se ferment » était devenu « s'ouvrir », « fuel », « huile » ;
- les extraits exacts ne viennent plus de la page d'un autre appareil.

Les deux derniers datent d'après la mesure : ils ne sont pas comptés dans le tableau.
