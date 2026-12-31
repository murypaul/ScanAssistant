# Guide utilisateur

*[English version available here](USER_GUIDE.md).*

Ce guide couvre le flux complet : créer une campagne, mener une session de
capture, et tout ce que propose l'interface. Pour l'installation, voir
[`README.md`](README.md#français).

## Vue d'ensemble

Une **campagne**, c'est une session de numérisation : une arborescence de
dossiers, un fichier de réglages, et un inventaire (une liste CSV de noms à
attribuer, dans l'ordre). Une fois la campagne ouverte, le **mode capture**
fait le reste :

1. Vous posez un négatif sur la table lumineuse et déclenchez. L'appareil
   (ou son outil de transfert) écrit le fichier RAW dans le dossier
   surveillé.
2. L'application détecte le nouveau fichier, attend que sa taille se
   stabilise (signe que la copie est terminée), puis le déplace et le
   renomme selon la prochaine entrée de l'inventaire.
3. Un aperçu s'affiche avec le cadre détecté et un indicateur de confiance.
4. Les exports TIFF, JPEG maître et JPEG positif se génèrent en
   arrière-plan, métadonnées incluses.
5. Vous posez l'objet suivant. Le précédent est automatiquement validé dès
   l'arrivée du suivant — rejetez-le d'abord (`R`) si quelque chose
   clochait.

Rien n'est jamais supprimé : un RAW rejeté part dans `REJECTED/`, un
fichier remplacé part dans `BACKUP/`, et le dossier surveillé n'est vidé
que des fichiers déjà ingérés en toute sécurité.

Une campagne **Livre**, pour les registres, n'a pas de liste : les noms
viennent de la cote et de la page. Voir [Mode Livre](#mode-livre-registres).

## Créer une campagne

Depuis l'écran d'accueil, **Nouvelle campagne** ouvre un assistant en
plusieurs étapes :

1. **Identité** : nom, description, opérateur, institution, support, et le
   **Mode de prise de vue** : **Négatif (positif inversé)** (le déroulé que
   décrit surtout ce guide), **Master (TIFF + JPEG, sans inversion)** pour
   des objets comme les monnaies (voir [Mode
   master](#mode-master-objets-monnaies)), **Simple (RAW seul)**, ou **Livre**
   pour les registres, dont l'assistant n'a que trois pages (voir [Mode
   Livre](#mode-livre-registres)).
2. **Dossiers** — emplacement de la campagne, et quel dossier surveiller
   pour les fichiers entrants (les fichiers qui y sont déposés sont
   déplacés dans la campagne une fois vérifiés).
3. **Nommage** : choisir d'où viennent les noms des images. **Liste CSV** :
   choisir le fichier d'inventaire ; l'application détecte son format et
   vous demande de confirmer quelle colonne contient les noms, avec un
   aperçu et un rapport de validation avant l'import. **Étiquettes idno** :
   aucun fichier nécessaire, chaque série est nommée d'après l'idno lu sur
   son étiquette, voir [Nommage par idno](#nommage-par-idno).
4. **Prise de vue et cadrage** : orientation par défaut, mode de dimensions
   de sortie, marges, recadrage automatique activé ou non. En mode *Simple*
   (RAW seulement, fichiers renommés et déplacés sans détection de cadre ni
   aucun export TIFF/JPEG/positif), les étapes Recadrage et Exports de
   l'assistant sont sautées, aucune des deux ne s'appliquant. En mode
   *Master*, cette étape devient **Cadre carré**.
5. **Exports** — réglages pour le TIFF, le JPEG maître et le JPEG positif.
   Le positif est produit par un moteur en domaine de densité qui
   reconstitue le procédé de tirage argentique (base du film, puis réponse
   du film, puis réponse du papier) au lieu d'étirer une image déjà inversée
   — voir [Réglage des positifs](#réglage-des-positifs).
6. **Métadonnées** — champs IPTC écrits sur chaque export (créateur,
   institution, copyright, collection, mots-clés).
7. **Récapitulatif** — vérification, puis création. Tout reste modifiable
   ensuite depuis l'écran projet.

Une campagne existante n'est jamais écrasée : l'assistant demande un autre
nom.

## L'écran projet

Il s'ouvre en dehors du mode capture. Un bouton **Démarrer la prise de vue**
reste visible en permanence sous les onglets — plus rapide à atteindre que
le menu ou le raccourci clavier. Onglets : **Résumé**, **Dossiers**, **Prise
de vue**, **Cadrage**, **Exports**, **Métadonnées**, **CSV** (appelé
**Images** pour une campagne idno, où il liste une ligne par image prise ;
table de l'inventaire, avec recherche, filtre par état, positionnement du
curseur sur une ligne « à faire », ou clic droit sur une ligne « fait » pour
**Refaire cette image…** — la remet en attente d'une nouvelle prise sous le
même nom, sans toucher aux fichiers déjà produits tant que la nouvelle prise
n'est pas réellement arrivée, moment où le panneau de conflit de nom
habituel laisse choisir quoi faire des anciens ; disponible ici ou en pause,
jamais pendant une capture active), **Traitements en cours** (même liste en
lecture seule que le panneau dédié de l'écran capture — nom et type de
dérivé pour chaque tâche encore en attente, mise à jour même en dehors d'une
session de capture active, par exemple pendant qu'une régénération lancée
depuis **Statistiques…** tourne encore en arrière-plan), et **Journal**
(événements du jour, filtrables, avec un raccourci vers le dossier de logs).

Chaque changement de réglage est appliqué et enregistré immédiatement — il
n'y a pas d'étape de sauvegarde séparée.

L'onglet **Résumé** propose un bouton **Réinitialiser la campagne…**
(confirmation obligatoire) pour repartir de zéro : chaque ligne repasse à «
à faire », le curseur revient au début, et les exports TIFF/JPEG déjà
produits sont supprimés (toujours régénérables depuis les RAW). Les négatifs
capturés ne sont jamais supprimés — ils sont déplacés dans un dossier
horodaté sous `BACKUP/`, de sorte que le dossier RAW redevienne vide et prêt
pour de nouvelles prises sous les mêmes noms, sans jamais rien perdre. Les
paramètres de la campagne eux-mêmes ne sont pas touchés. Le dossier
`UNNAMED/`, s'il existe, y est déplacé aussi.

Pour une campagne Livre, l'écran diffère : voir
[Après la séance](#après-la-séance).

Pour une campagne idno, les réglages de nommage se trouvent dans l'onglet
**Prise de vue**, sous **Noms tirés des étiquettes idno** ; ils sont en
lecture seule pendant une capture.

## Mode capture

Les menus affichent les touches ; les entrées indisponibles sont grisées.
Les opérations incompatibles (prise de vue, recentrage, vérification des
cadres, copie) sont refusées avec un message.

Utilisable en plein écran, une image à la fois :

```
┌──────────────────────────────────────────────────────────────────────────┐
│ Fichier  Campagne  Prise de vue  Traitement  Métadonnées  Affichage  Aide│
├──────────────────────────────────────────────────────────────────────────┤
│  NEG_00125            ● FIABLE 0.94                                      │
├──────────────────────────────────────────────────────────────────────────┤
│                                                                          │
│                  [ aperçu de l'image courante ]                          │
│              cadre détecté en surimpression, coloré                      │
│                                                                          │
├──────────────────────────────────────────────────────────────────────────┤
│  suivant : NEG_00126  exports en attente : 2  127/842 · 15 %             │
│  Exports terminés (NEG_00124)                   ● PRISE DE VUE           │
└──────────────────────────────────────────────────────────────────────────┘
```

Rien n'est jamais dessiné par-dessus l'image elle-même à part le cadre
détecté — nom, confiance et progression vivent dans des bandeaux
au-dessus et en dessous de l'aperçu. Le cadre superposé est vert
(fiable), orange (à vérifier), ou rouge (indéterminé — repli sur l'image
entière) ; il porte un liseré sombre des deux côtés de sa couleur pour
rester visible quelle que soit la teinte propre du négatif. `T` bascule
vers l'aperçu du cadre réellement appliqué (plutôt que le cadre brut
avec surimpression).

Dans une campagne négatif, la photo s'affiche dès son arrivée, sous un voile
gris tant que son cadre n'est pas trouvé. `R` la rejette aussitôt. `Entrée`
la valide dès que le cadre est trouvé. Si la photo suivante arrive avant, la
précédente est gardée et ses exports attendent le cadre. Sans cadre au bout
de 30 secondes, le voile se lève et un bandeau le dit : appuyez sur `C`, ou
rouvrez l'image puis `C`. L'historique marque **Cadre non vu** une image
quittée avant que son cadre ait été montré : cliquez-la pour vérifier. Pour
retirer le voile, décochez **Fichier > Préférences… > Général > Photo voilée
tant que le cadre n'est pas détecté**.

Un petit histogramme de luminance, translucide, se trouve dans un coin de
l'aperçu — un repère rapide sur l'exposition. Il ne suit que la vue négatif,
pas le basculement vers l'aperçu maître ci-dessus. Il n'y a pas d'aperçu
positif pendant la capture : le jugement de tonalité se fait entièrement
dans l'écran dédié [Réglage des positifs](#réglage-des-positifs), après la
capture — voir plus bas. La capture elle-même se juge sur le négatif brut et
son histogramme.

Après chaque prise RAW, la barre d'information signale les hautes lumières
brûlées, mesurées sur les données du capteur (pas sur l'aperçu), environ une
demi-seconde après l'affichage de l'aperçu : **Hautes lumières RAW : OK**,
ou **Hautes lumières RAW brûlées : R 0,40 %, G 0,15 %** (les canaux
au-dessus du seuil). Si la mesure échoue : **Hautes lumières RAW : non
mesurées, RAW intact** ; la prise est intacte. Rien n'est affiché pour un
fichier TIFF, PNG ou JPEG. L'histogramme porte une marque rouge en haut à
droite quand le RAW est brûlé, et une marque bleue en haut à gauche quand
plus du seuil des pixels de l'aperçu sont noir pur. Le seuil est de 0,1 %
des photosites ; on le change par `thresholds.highlight_clip_pct` (0,01 à
50) dans `config.json` (pas de champ dans les préférences).

**Prise de vue > Renommer l'image en cours…** renomme l'image en cours de
revue — son RAW, son sidecar et tout export déjà produit sont déplacés
ensemble, en place. En mode *Simple*, où renommer à la volée est le
principal moyen de corriger un nom, cette action est liée à une touche
dédiée (`N`) plutôt que réservée au menu. Renommer vers un nom déjà utilisé
ouvre le même panneau de [conflit de nom](#conflits-de-noms) qu'un fichier
entrant en conflit — reprendre un nom volontairement (rattraper une mauvaise
prise) est une opération normale, pas une impasse.

Si une prise arrive alors que toutes les lignes de l'inventaire ont déjà
été utilisées, ce même champ de renommage s'ouvre automatiquement, vide,
directement sur l'écran de capture — tapez un nom et appuyez sur Entrée
pour classer cette image sous ce nom, sans avoir à ajouter de ligne au
CSV. Échap laisse l'image en attente ; le champ se rouvre à la prochaine
tentative de capture.

## Nommage par idno

Une campagne idno n'a pas de liste CSV : les images sont nommées d'après
l'**idno** (numéro d'inventaire) de l'objet photographié, lu sur son
étiquette. Choisir **Étiquettes idno** à l'étape **Nommage** de l'assistant
de nouvelle campagne. Les réglages, tous accompagnés d'un aperçu en direct
des noms obtenus sur un **Idno d'exemple** :

- **Formule du nom** : doit contenir `{idno}` et un seul compteur fait de
  signes `#` ; par défaut `{idno}-###`, qui donne `2024_5_4-001`,
  `2024_5_4-002`...
- **Premier numéro** de la série.
- **Remplacements de caractères** : par défaut, un `.` dans l'idno devient
  `_`.
- **Motif attendu de l'idno** : expression régulière facultative. Un idno
  qui ne la respecte pas déclenche seulement un avertissement ; il est
  accepté.
- **Nom de la charte couleur** : par défaut `{idno}-000`, sans compteur.

Sur l'écran de capture, un **champ idno** se trouve à côté du nom de
l'image. Une douchette de codes-barres ou DataMatrix en mode clavier y tape
simplement l'idno suivi d'Entrée ; on peut aussi appuyer sur `F2` et le
taper. Entrée valide l'idno et **ne** valide **pas** l'image courante ;
Échap remet l'idno précédent et n'arrête pas la capture. Sous le champ,
**Prochain nom** affiche le nom que recevra la prochaine image.

- Chaque image prend l'idno en vigueur au moment de son arrivée : changer
  d'idno pendant qu'un fichier attend ne change pas ce fichier.
- Un fichier qui arrive avant toute saisie d'idno reste intact dans le
  dossier surveillé, le bandeau demande l'idno, et le fichier est nommé
  dès qu'on le saisit. Rien n'est perdu pendant l'attente.
- Un idno qui a déjà des images continue au premier numéro libre, et le
  bandeau indique combien d'images il compte déjà. Lire deux fois la même
  étiquette ne change rien.
- Un nom impossible à construire (à cause de la formule, par exemple)
  laisse l'image en attente et le bandeau en donne la raison ; modifier
  l'idno ou les réglages de nommage.
- Une photo prise sous le mauvais idno se rejette (`R`) ; saisir le bon idno
  et reprendre la photo. **Prise de vue > Renommer l'image en cours…**
  fonctionne toujours et conserve l'idno de l'objet photographié.

**Charte de couleurs.** Appuyer sur le bouton **Charte** (ou **Prise de
vue > Prochaine photo = charte couleur**) avant la première photo d'une série :
la photo suivante est nommée `{idno}-000`, ne prend aucun numéro de la
série, et est marquée `colour-chart` dans ses métadonnées. Appuyer de
nouveau sur le bouton ou sur Échap pour la désarmer. C'est facultatif et
aucune touche n'est attribuée par défaut (en choisir une dans les
préférences si besoin).

**Remise à 001.** Quand un idno a déjà des images, le bandeau propose
**Redémarrer à 001** ; la même action est dans **Prise de vue > Redémarrer
la numérotation de l'idno**. Elle demande, dans le bandeau, « Redémarrer ...
à 001 ? n image(s) et leurs fichiers vont dans BACKUP. » : appuyer sur
**Confirmer** (ou **Annuler** ; la demande expire après 30 secondes, et
Entrée ne confirme pas). L'ancienne série, charte comprise, part dans
`BACKUP/` et l'image suivante redevient `-001` ; rien n'est supprimé.
L'action est refusée tant qu'une image de la série est en revue ou en cours
d'export : la valider ou attendre, puis réessayer. Si elle est interrompue,
la répéter pour la terminer.

L'idno brut, tel que saisi ou lu, est écrit dans le champ XMP
`AOSourceInvNo` (affiché par exiftool sous le nom `ArtworkSourceInventoryNo`) des fichiers TIFF, JPEG maître et JPEG positif et du
sidecar du RAW.

## Mode master (objets, monnaies)

Pour des objets photographiés à plat, comme les monnaies et les médailles,
pas pour des négatifs. Rien n'est inversé ; le cadre carré suit la monnaie.
Chaque image donne un TIFF 16 bits (sans compression), un JPEG maître pleine
taille (4:4:4, courbe sRGB exacte) et aucun positif.

**Photographier des monnaies, pas à pas**

1. **Nouvelle campagne**. À la première page, régler **Mode de prise de
   vue** sur **Master (TIFF + JPEG, sans inversion)**.
2. **Nommage** : choisir **Étiquettes idno** (voir [Nommage par
   idno](#nommage-par-idno)). Avec `{idno}-###` par défaut, l'avers est
   `-001` et le revers `-002` : l'ordre de prise de vue.
3. Page **Cadre carré** : **Côté du carré (% du petit côté)** règle le
   premier cadre (100 par défaut). Cocher **Vue assemblée avers + revers**
   pour obtenir l'image combinée (ci-dessous). La page **Exports** ne
   propose que le TIFF et le JPEG maître.
4. Lancer la capture. Saisir l'idno, photographier l'avers, retourner la
   monnaie, photographier le revers. Saisir l'idno suivant pour la monnaie
   suivante. Facultatif : appuyer sur **Charte** avant la première photo
   pour photographier une charte de couleurs.

**Cadre carré.** À chaque prise, le cadre est centré sur la monnaie, avec
une marge de 10 % par défaut. Toutes les faces d'un numéro ont la même
taille. Quand une monnaie est près du bord de la photo, le cadre est
resserré, jusqu'à une marge de 5 %. Si la monnaie n'est pas trouvée, le
cadre précédent est gardé et la barre d'état le dit. Pour ajuster : les
flèches le déplacent d'1 pixel d'aperçu (Maj : 10), `+` / `-` le
redimensionnent, ou le glisser, lui ou ses bords. Il reste toujours carré.
`C` le centre sur la monnaie. La rotation du cadre (Ctrl+flèches) est
inactive ; `V` fait toujours tourner l'image.

**Vue avers + revers.** Case cochée, dès que `-001` et `-002` d'un idno sont
exportés, `ASSEMBLY/{idno}-000.jpg` est écrit : avers à gauche, revers à
droite, à la même échelle, sans fond ajouté ni rotation. Avec **Fondre la
jointure** (activé par défaut), le fond est harmonisé à la jonction des deux
faces ; les monnaies ne sont pas touchées. Il est refait automatiquement
quand une face est rejetée, renommée, refaite ou réexportée. La photo de
charte s'appelle alors `{idno}-C` (et non `{idno}-000`). Seuls `-001` et
`-002` sont utilisés. Le fichier garde la relation aux deux faces dans ses
métadonnées.

Si les deux cadres n'ont pas la même taille, aucune vue n'est faite et un
bandeau indique « Pas de vue avers + revers pour <idno> : les deux faces
n'ont pas la même taille de cadre. » Donner le même cadre aux deux faces,
puis refaire l'une d'elles. Si le fichier ne peut pas être écrit, le bandeau
indique « Vue avers + revers de <idno> non écrite : <raison>. Les deux faces
sont intactes. »

**Fin de campagne de monnaies**

1. Arrêter la capture, ouvrir **Campagne > Statistiques…**, vérifier **Marge
   autour de la pièce (%)** et cliquer sur **Recentrer tous les cadres**.
   Nécessaire pour les campagnes faites avant la 1.26.0 : leurs cadres et
   leurs vues ne changent qu'à ce moment. Les RAW ne sont jamais touchés ;
   les cadres corrigés à la main sont gardés, sauf si **Aussi les cadres
   corrigés à la main** est coché.
2. Ouvrir **Campagne > Vérifier les cadres…**. **À vérifier** liste les
   images douteuses. Entrée ou double-clic en ouvre une : les flèches
   déplacent le cadre (Maj : ×10), `+` / `-` le redimensionnent pour toutes
   les faces du numéro, `C` le centre sur la monnaie, `Ctrl+Z` annule, `O`
   (**Cadre juste**) la retire de la liste, Page préc. / Page suiv. changent
   d'image, Échap revient. Les fichiers sont refaits quand on quitte
   l'image.
3. **Campagne > Exporter les résultats…** (voir [Exporter les
   résultats](#exporter-les-résultats)).

En ligne de commande : `python -m scanassistant recenter --project <campagne>`
(`--force` refait tous les fichiers, `--include-corrected` déplace aussi les
cadres corrigés à la main).

Sur l'écran projet, le cadrage et les exports sont verrouillés dans ce mode.
Une version antérieure à 1.23.0 refuse d'ouvrir une campagne master.

## Mode Livre (registres)

Pour les livres et registres photographiés un côté des feuillets à la fois :
toutes les pages droites, puis toutes les pages gauches. Les RAW sont nommés
d'après la cote et la page. Une campagne Livre ne garde que les RAW : ni
cadre, ni TIFF ou JPEG, ni export, ni liste CSV.

Ce mode est nouveau : vérifiez les premiers fichiers de `RAW/` contre leurs
pages.

### Avant le premier registre

1. Activer l'appareil : **Fichier > Préférences… > Appareil**, cocher
   **Activer l'appareil relié (déclenchement et live view)**, puis relancer
   l'application. Voir [Capture
   tethered](#capture-tethered-live-view-et-déclenchement-à-distance).
2. Sur l'appareil, régler la qualité d'image sur RAW. Le brancher et
   l'allumer.
3. Prévoir un dossier vide comme dossier surveillé.

### Créer la campagne

**Nouvelle campagne**, trois pages :

1. **Identité** : nom, **Mode de prise de vue** sur **Livre**, et **Chiffres
   du numéro de page** (3 ou 4).
2. **Dossiers** : emplacement de la campagne et dossier surveillé.
   L'application propose ceux de la dernière campagne, le dossier surveillé
   seulement s'il est vide.
3. **Récapitulatif** : vérifier, puis **Créer la campagne**.

Puis **Démarrer la prise de vue** (`F5`).

### Photographier un registre

1. Appuyer sur `F2`, taper la cote puis `Entrée`, ou scanner son code-barres.
   La taper telle qu'elle est écrite, par exemple `5 MI 12` : les noms de
   fichiers utilisent `5_MI_12`. `Échap` remet la cote précédente.
2. Appuyer sur `L` pour le live view.
3. Pour commencer un registre plus loin que la page 1, taper la page dans
   **Première page** (affiché tant que la cote n'a pas de photo) puis
   `Entrée`.
4. Vérifier le prochain nom, affiché en grand sous l'image, puis appuyer sur
   `Espace` (ou cliquer **Photographier**). Photographier avec `Espace`, pas
   avec le bouton de l'appareil.
5. Tourner le feuillet et appuyer de nouveau sur `Espace` : la photo suivante
   est la prochaine page vide du même côté (1, 3, 5...).
6. Appuyer sur `S` pour changer de côté, ou cliquer **Pages gauches** /
   **Pages droites**. Les droites sont impaires, les gauches paires.

Les couvertures sont dans la suite : la page 1 est le plat, la page 2 le
contreplat. La dernière photo s'affiche dans un coin du live view ; `I` ou un
clic les échange. La colonne de gauche montre les pages du registre.

Pour changer de registre, scanner ou taper une autre cote. Chaque registre
garde ses pages. Une cote qui ne diffère que par la casse ou les espaces est
le même registre. Une cote dont les noms de fichiers se mêleraient à ceux
d'une autre est refusée.

### Noms

| Cas | Nom |
| --- | --- |
| Page | `5_MI_12-045` |
| Page à plusieurs vues | `5_MI_12-045-001`, `-002` |
| Première pièce jointe de la page 45 | `5_MI_12-045_1`, vues `-001`, `-002` |
| Double page | une vue de plus de la page en cours, ou le numéro de la page si elle n'a pas de photo |

Quand une page reçoit une seconde vue, la première est renommée de `-045` en
`-045-001`.

### Gestes

Appuyer sur la touche, ou cliquer le bouton, avant la photo concernée.

| Touche | Bouton | Effet |
| --- | --- | --- |
| J | **Pièce jointe** | La photo suivante est un document volant rattaché à la page en cours |
| M | **Même sujet** | La photo suivante est une vue de plus de la dernière page ou pièce, ou de celle choisie |
| O | **Garder la pièce ouverte** | Chaque photo s'ajoute à la pièce jusqu'à **Retour aux pages** (`O` de nouveau). `S` change de côté dans une pièce reliée |
| D | **Double page** | La photo suivante couvre les deux pages de l'ouverture ; la page d'en face reste à prendre |
| P | **Pièce plus tard** / **Page N plus tard** | Case vide choisie : la sauter pour l'instant (la cliquer pour la prendre ensuite). Sinon : réserver un numéro de pièce sur la page en cours. `P` de nouveau annule |
| A | **Alerte** | Signale la photo, motif facultatif. `Entrée` referme le motif. Motif vide, `Espace` garde l'alerte et prend la photo suivante |
| Retour arrière | **Reprendre la suite** | Abandonne le geste ou le choix en cours |

Les alertes et les « plus tard » sont gardés dans la campagne ; ils ne sont
pas écrits dans les fichiers image.

Cliquer une case vide pour la remplir avec la prochaine photo. Cliquer une
page ou une pièce pour voir ses vues ; `Gauche` et `Droite` passent de l'une à
l'autre, **Fermer** revient. Les filtres **Tout**, **Plus tard** et
**Alertes** limitent la colonne.

### Refaire une photo

1. Cliquer la page, la pièce ou la vue. Sans choix, `R` vise la dernière
   photo.
2. Appuyer sur `R`. Le fichier va dans `REJECTED/` et l'alerte est retirée.
3. Appuyer sur `Espace` pour la refaire sous le même nom, ou sur `Retour
   arrière` pour laisser la place vide.

`R` est refusé tant qu'une photo est en réception : appuyez de nouveau quand
elle est rangée.

### Corriger des noms

Aucune photo n'est refaite. Chaque action affiche une phrase qui dit ce qui
change ; cliquer **Renommer** pour le faire, ou **Annuler**.

- Un feuillet a été sauté : cliquer la première page mal numérotée, puis
  **Page oubliée avant N**. Ce côté avance d'un feuillet à partir de là, et N
  devient la prochaine à prendre.
- Une page en trop a été prise puis rejetée : cliquer la case vide, puis
  **Refermer le vide N**.
- Cote mal saisie : **Corriger la cote**, à côté de la cote, taper la bonne
  puis `Entrée`.

### Arrêter et reprendre

`Échap` ferme ce qui est ouvert ou choisi ; sinon il arrête la prise, après
l'arrivée de la dernière photo. Rouvrir la campagne et **Démarrer la prise de
vue** : les pages sont telles que vous les avez laissées. Vérifiez le
prochain nom avant la première photo. Un bandeau nomme toute photo non
enregistrée ou restée sur la carte.

### Messages

| Bandeau | Que faire |
| --- | --- |
| **Appareil non piloté** | Arrêter, activer l'appareil dans les préférences, relancer |
| **Boîtier non détecté** | Le brancher, l'allumer, `Espace`. Aucune page n'est prise |
| **Non enregistrée** | Cliquer la case vide, puis `Espace` |
| **Resté sur la carte de l'appareil** | Vérifier la dernière page |
| **Aucune cote** | La scanner ou la taper, puis `Espace` |
| **Renommage inachevé** | Attendre : nouvel essai tout seul |

Si l'application ne pilote pas l'appareil, chaque fichier qui arrive dans le
dossier surveillé prend la page suivante, dans l'ordre d'arrivée.

### Après la séance

Sur l'écran projet, **Résumé** montre un bloc par cote : photos, dernières
pages droite et gauche, pages sans photo, côté en retard, « plus tard », pages
à refaire et alertes. L'onglet **Images** liste une ligne par photo ;
recherche par cote ou par nom (`Ctrl+F`). Les réglages de cadrage et d'exports
ne sont pas affichés. Une fois des photos prises, les chiffres et les
remplacements sont verrouillés. Pour copier la campagne, voir [Exporter les
résultats](#exporter-les-résultats).

## Raccourcis clavier

Tout ce qui suit se fait sans toucher la souris, qui reste disponible à tout
moment. Les raccourcis reposent sur des lettres (indépendants de la
disposition du clavier). Ce sont les valeurs par défaut — modifiez-les
depuis **Fichier > Préférences… > Raccourcis** (cliquez sur la touche
actuelle, puis appuyez sur la nouvelle). Les déplacements et la rotation du
cadre (flèches, +/−, Ctrl+flèches) restent fixes — c'est un geste spatial,
pas un raccourci à choisir — de même que le rôle d'Échap comme annulation
dans le panneau de conflit de nom. Tab reste reconfigurable en Capture
(ci-dessous) mais garde toujours son rôle habituel de navigation entre
champs/options dans le panneau de conflit de nom, puisqu'un seul des deux
contextes est actif à la fois.

### Capture

| Touche | Action |
| ------ | ------ |
| Entrée | Valider l'image courante (équivaut à l'arrivée de la suivante) |
| R | Rejeter l'image courante |
| V | Rotation 90° (cycle 0°→90°→180°→270°) — Maj+V tourne dans l'autre sens |
| Ctrl+G | Aller à un nom déjà en attente (autocomplétion à la saisie) |
| C | Recalculer le cadre (relance la détection automatique). En mode master : centrer le cadre carré sur la monnaie |
| T | Basculer l'aperçu maître (cadre appliqué) |
| K | Cycler l'aperçu (négatif → maître), même bascule que T — Maj+K cycle dans l'autre sens |
| Tab | Pause / reprendre |
| Espace | Déclencher une capture à distance (appareil tethered uniquement, voir [Capture tethered](#capture-tethered-live-view-et-déclenchement-à-distance) ci-dessous) |
| L | Activer/désactiver le live view (appareil tethered uniquement) |
| H | Afficher/masquer le panneau du live view |
| X | Afficher/masquer les repères de cadrage du live view (symbole de centrage) |
| B | Éclaircir le live view (affichage seul) |
| Z | Zoom 100 % du live view (boîtier) |
| W | Choisir la balance des blancs sur un point neutre de l'aperçu (cliquer après avoir appuyé sur W) — s'applique au reste de la séance, aperçu et exports ; Échap annule |
| F11 | Plein écran |
| Échap | Arrêter la capture (retour à la préparation ; les exports continuent) |
| F2 | Mettre le focus sur le champ idno et sélectionner son texte (campagnes idno seulement ; Entrée valide, Échap remet l'idno précédent) |
| (aucune) | Marquer la prochaine photo comme charte de couleurs (campagnes idno seulement ; non attribuée par défaut, à choisir dans les préférences) |

### Mode Livre

`Espace`, `R`, `F2`, `L`, `H`, `X`, `B`, `Z`, `Tab` et `Échap` agissent comme
ci-dessus (`F2` va à la cote). Les touches de cadre, de balance des blancs et
de renommage n'agissent pas. Si une touche choisie auparavant pour la prise
est l'une de celles-ci, l'action Livre garde sa touche par défaut ou n'en a
pas : voir les préférences.

| Touche | Action |
| ------ | ------ |
| J | Pièce jointe |
| M | Même sujet |
| O | Garder la pièce ouverte / retour aux pages |
| P | Plus tard |
| A | Alerte |
| D | Double page |
| S | Changer de côté (pages gauches ou droites) |
| Retour arrière | Reprendre la suite, ou passer une photo rejetée |
| Gauche / Droite | Vue précédente / suivante |
| I | Échanger live view et photo |

### Ajuster le cadre

Aucun mode à activer — toujours disponible sur l'aperçu négatif brut
(y ramène automatiquement si l'aperçu maître était affiché) :

| Entrée | Action |
| ------ | ------ |
| Flèches | Déplacer le cadre d'1 pixel d'aperçu (Maj : ×10) |
| + / − | Agrandir / réduire de 1 % (Maj : 5 %), centre conservé |
| Ctrl+← / Ctrl+→ | Rotation ∓0,1° (Maj : ×10), bornée à ±45° |
| G | Afficher/masquer les guides règle des tiers |
| Glisser un bord ou un coin (souris) | Redimensionner depuis ce côté/coin |
| Glisser l'intérieur (souris) | Déplacer tout le cadre |

Rien à valider ni à annuler — l'aperçu se met à jour immédiatement, et
l'export réel (TIFF/JPEG maître/positif de lecture) n'est produit qu'une
seule fois, à partir du cadrage sur lequel vous vous êtes arrêté, au
moment de passer à l'image suivante ou d'accepter/rejeter l'image en
cours. Retoucher un cadrage plusieurs fois avant de passer à la suite ne
produit jamais plus qu'un seul export final. En cas d'erreur, glissez le
cadre en arrière ou appuyez sur `C` pour revenir à la détection
automatique. En [mode master](#mode-master-objets-monnaies), le cadre reste
carré et suit la monnaie ; Ctrl+flèches gauche et droite sont sans effet.

### Balance des blancs

La balance des blancs automatique du boîtier dérive d'une prise à l'autre
selon ce qui se trouve dans le cadre — mais la table lumineuse en dessous
reste la même pour toute la séance, donc une balance fixée une fois pour
toutes donne un rendu plus cohérent qu'une estimation refaite à chaque
négatif.

Appuyez sur `W` sur la première capture de la séance (une vue de la table
à vide convient bien) — le curseur devient une croix — puis cliquez sur un
point neutre de l'aperçu. Cette balance s'applique ensuite à la fois à
l'aperçu à l'écran et à chaque export, pour toute la durée où la campagne
reste ouverte (un arrêt/reprise de la capture ne la réinitialise pas).
`W` à nouveau ou Échap annule la sélection sans rien changer.

### Panneau de conflit de nom

| Touche | Action |
| ------ | ------ |
| 1 / 2 / 3 | Choisir l'option correspondante |
| Tab / Maj+Tab | Naviguer entre options et champs |
| Entrée | Valider l'option sélectionnée |
| Échap | Équivaut à l'option 1 avec un champ vide |

### Écran de réglage des positifs

Ctrl+clic/Maj+clic (souris) sélectionne aussi plusieurs vignettes dans
la grille.

| Touche | Action |
| ------ | ------ |
| Entrée | Applique les réglages de l'image courante et avance directement, sans attendre que vous la quittiez — quitter une image autrement (clic sur une autre vignette, Échap) la revoit déjà d'elle-même |
| V / Maj+V | Fait pivoter l'image de 90° dans le sens horaire / antihoraire — pour une orientation manquée en Capture, corrigée une fois qu'on juge la tonalité ici. Réexporte aussi le TIFF/JPEG master, pas seulement le positif |
| Ctrl+← / Ctrl+→ | Fait pivoter le cadre de contenu de 0,1° (Maj : 1,0°), borné à ±45° — même convention que la rotation du cadre support en Capture |
| Flèches | Déplace le cadre de contenu de 1 px (Maj : 10 px) — même convention que le déplacement du cadre support en Capture |
| Espace | Image suivante dans la liste filtrée — sans confirmer. Ignoré si pressé à nouveau avant que l'image précédente ne soit réellement apparue, pour qu'un double appui impatient ne saute pas une image |
| Page préc. / Page suiv. | Image précédente / suivante, avec un saut plus large dans la même liste |
| Ctrl+A | Sélectionner toutes les images du filtre actif |
| Ctrl+Entrée | Appliquer à la sélection — copie les réglages de tonalité de l'image courante vers la sélection (Dmin exclu par défaut) |
| Ctrl+Z / Ctrl+Y | Annuler / rétablir le dernier réglage confirmé ou la dernière propagation |
| Échap | Fermer l'écran, retour au projet |

### Partout ailleurs

| Touche | Action |
| ------ | ------ |
| Ctrl+N | Nouvelle campagne |
| Ctrl+O | Ouvrir une campagne |
| Ctrl+Q | Quitter |
| F5 | Démarrer la capture |
| Ctrl+F | Rechercher dans le visualiseur CSV |
| F1 | Cette liste de raccourcis, en tableau (grisé : inutilisé dans cette campagne) |
| F11 | Plein écran |
| Alt+lettre | Ouvrir le menu correspondant |

## Capture tethered (live view et déclenchement à distance)

Optionnel, désactivé par défaut (à activer dans **Fichier > Préférences… >
Appareil** — prend effet au prochain démarrage de l'application). Le
firmware Nikon éteint l'écran arrière de l'appareil tant qu'il est connecté
en USB : impossible de voir ce qu'on cadre sur l'appareil lui-même — cette
fonctionnalité affiche le flux en direct à l'écran à la place, et permet de
déclencher au clavier. Elle ne remplace pas le chargement du film et le
cadrage à la main, et ne pilote à distance ni l'exposition, ni l'ISO, ni
l'ouverture, ni la mise au point — seuls le flux en direct et le
déclenchement sont concernés.

**Changer l'exposition pendant une séance**

1. Appuyer sur `L` pour fermer le live view.
2. Régler le boîtier avec ses molettes et ses menus.
3. Appuyer sur `L` pour rouvrir le live view.

La première photo après l'allumage du boîtier peut être plus lente quand la
carte mémoire est pleine.

Le **Nikon D750** est le premier boîtier pris en charge (USB/PTP). Avant
de connecter l'appareil :

- Sur l'appareil, régler **menu Setup > USB** sur **PTP/MTP** (pas
  *Mass Storage*) — sinon l'OS le monte comme un simple disque USB au
  lieu d'un appareil photo.
- Sur Linux Mint (et les autres bureaux Cinnamon/GNOME), le service
  `gvfs`/`gvfsd-gphoto2` de l'OS tente de capter l'appareil en premier et
  peut bloquer l'application avec un message « connexion USB déjà
  utilisée » — le fermer (ou désactiver le démarrage automatique de
  `gvfsd-gphoto2` et `gvfs-gphoto2-volume-monitor`) avant d'ouvrir le
  mode capture.
- L'appareil ne tenant qu'une seule connexion USB à la fois, le dossier
  surveillé de la campagne ne peut pas être le point de montage de la
  carte mémoire tant que la capture tethered est active — pointez-le
  plutôt vers un dossier local ordinaire (le fichier déclenché y est
  téléchargé automatiquement).

Une fois activé et l'appareil connecté :

- **`Espace`** photographie toujours, même après un clic dans le panneau du
  live view.
- Une photo prise avec le bouton de l'appareil n'est pas rangée aussitôt. Au
  `Espace` suivant, elle va dans le dossier `UNNAMED/` de la campagne sous
  son nom d'appareil, ou reste sur la carte, et le bandeau la nomme. Dans une
  campagne Livre, elle reste sur la carte. Une photo encore sur la carte à
  l'arrêt de la prise est nommée aussi : copiez-la depuis la carte.
- Un téléchargement n'écrase jamais une photo encore en attente dans le
  dossier surveillé.
- **`L`** active/désactive la vignette de live view, dans un coin de la
  zone d'aperçu. Elle ne démarre jamais toute seule — l'activer maintient
  le miroir de l'appareil relevé, pensez à la désactiver une fois le
  cadrage vérifié.
- **`Espace`** déclenche l'obturateur à distance et télécharge le RAW
  obtenu directement dans le dossier surveillé, sur cette même
  connexion — rien à brancher, débrancher ou remonter entre deux prises.
  Il suit ensuite exactement le même chemin qu'un fichier transféré à la
  main : nommage, aperçu, exports fonctionnent de la même façon. Le
  négatif reste par ailleurs sur la carte mémoire, donc une connexion
  coupée ou un téléchargement en échec ne fait perdre aucune prise.
- Faites glisser le curseur d'opacité de la vignette pour voir au travers
  le dernier aperçu accepté ; cliquez sur la vignette pour l'agrandir et
  utilisez la molette/le glissement de la souris pour zoomer et vous
  déplacer, cliquez à nouveau (ou sur l'icône de réduction) pour revenir à
  la petite vignette. Agrandir ne zoome pas le boîtier : appuyez sur `Z` ou
  **100%** pour vérifier la mise au point.
- Faites glisser un bord ou un coin de la petite vignette pour l'étirer.
- **`X`** ou le bouton **+** affiche le symbole de centrage. **Fichier >
  Préférences… > Appareil** règle **Repère** (avec
  **Automatique (grande croix en mode Master)**, la croix est petite hors de
  ce mode) et **Couleur**. En mode master, des
  traits de marge en pointillés montrent jusqu'où la monnaie peut approcher
  du bord, et une fois la première face d'un numéro prise, son contour aide
  à placer la seconde.
- **`B`** éclaircit le live view seul (x1 à x8) : la prise et l'alerte de
  hautes lumières sont inchangées.
- **Tourner les photos de 180° comme le live view** (même onglet, désactivé
  par défaut) : en mode master, chaque nouvelle photo démarre tournée de
  180°.
- Une image illisible est ignorée et la dernière reste à l'écran. Le live
  view repart seul si rien de lisible n'arrive ; s'il s'arrête, le bandeau
  dit d'appuyer sur `L`.
- Faites glisser la vignette repliée elle-même pour la repositionner où
  vous voulez sur l'aperçu (un simple clic l'agrandit toujours) — elle
  reste à sa place d'une session à l'autre.
- Si l'appareil est réglé en RAW+JPEG ou JPEG, un bandeau jaune indique
  **Appareil non réglé sur RAW seul : son JPEG reste sur la carte, pas dans
  la campagne. Réglez la qualité d'image sur RAW dans le menu de
  l'appareil.** Le RAW est ingéré comme d'habitude ; le JPEG reste sur la
  carte, jamais dans le dossier surveillé.
- Si l'appareil est tenu par le gestionnaire de fichiers (gvfs),
  l'application le libère et réessaie seule. Un appareil éteint, débranché
  ou qui ne répond plus est repéré en quelques secondes et reconnecté sans
  redémarrer l'application ; le live view revient s'il était ouvert. Aucune
  prise n'est redéclenchée.
- Le réglage de fréquence est un plafond, pas une garantie : le live view
  en USB 2.0 plafonne en général autour de 10-20 fps quel que soit le
  réglage choisi ; la vignette affiche la fréquence réellement atteinte à
  côté du réglage.

## Recadrage et confiance

Le cadre est détecté automatiquement sur l'aperçu embarqué, par vision
classique, sans présumer d'un ratio ou d'une taille — ce qui permet de
traiter des formats mélangés. Chaque détection reçoit un score de
confiance basé sur cinq critères indépendants : le taux de remplissage du
cadre, sa rectangularité, la plausibilité de sa taille, le contact avec le
bord de l'image, et sa solidité.

- **Fiable** (vert) — utilisé tel quel.
- **À vérifier** (orange) — mérite un coup d'œil avant de passer à la
  suite.
- **Impossible** (rouge) — un négatif très sous-exposé (contraste quasi
  nul avec la table lumineuse) reçoit d'abord automatiquement une seconde
  tentative plus poussée ; si elle échoue aussi, repli sur l'image entière
  non recadrée — à corriger manuellement si besoin (voir *Ajuster le
  cadre* ci-dessus).

Les corrections manuelles et les nouvelles détections ne régénèrent les
exports que de l'image concernée ; les images déjà finalisées restent
inchangées (pour celles-ci, passez plutôt par la vérification de
complétude et sa régénération).

## Réglage des positifs

Pas d'aperçu positif pendant la capture — le jugement de tonalité se fait
entièrement après coup, dans **Campagne > Réglage des positifs…** (aussi
accessible en dehors de la capture), un écran dédié qui prend toute la
fenêtre principale, comme le mode capture plutôt qu'une fenêtre flottante à
part. La capture elle-même se juge sur le négatif brut et son histogramme.

Un moteur en domaine de densité reconstruit le procédé de tirage argentique
lui-même plutôt que d'étirer une courbe déjà inversée : une base du film par
canal (Dmin, échantillonnée par défaut sur la bordure non exposée du négatif
lui-même — c'est ce qui absorbe un support jauni ou taché dans un résultat
neutre, et peut aussi se régler à la main, voir *Prélever la base du film*
plus bas), une courbe de réponse du film fixe, et une réponse papier
(exposition, contraste, point noir, compression douce des hautes lumières).
Un décodage RAW dédié et un rendu réel (de quelques secondes à plusieurs
dizaines de secondes par image selon la machine) — pendant la capture, il
tourne sur un bassin d'ouvriers séparé, dimensionné par **Préférences >
Traitement > Calculs simultanés (positifs)**, pour ne jamais ralentir
l'export TIFF/JPEG maître.

Le positif de lecture exclut aussi automatiquement la bordure non exposée
du négatif de son cadrage, dès qu'il peut distinguer les deux avec
confiance — le TIFF et le JPEG maîtres gardent toujours le négatif entier,
bordure comprise, pour la fidélité archivistique. L'exposition automatique
n'est plus faussée par cette bordure, que ce rognage supplémentaire
réussisse ou non. Une image dont le moteur n'est pas confiant — cadrage ou
tonalité — reste signalée pour vérification plutôt qu'acceptée en silence.

### L'écran de réglage

Une grille de vignettes (réutilisant les JPEG déjà exportés, sans nouveau
décodage) à gauche, filtrable par catégorie à cocher — **À revoir** par
défaut, mais aussi **Appliqué automatiquement** ou **Déjà confirmé à la
main**, si vous voulez les revérifier — avec sélection multiple (clic,
Ctrl/Maj+clic, ou `Ctrl+A` pour tout le filtre courant). Le panneau de
droite montre un rectangle de recadrage déplaçable sur l'aperçu complet (non
recadré), avec un bouton **Redétecter le cadre** pour le cas rare où vous
voulez une nouvelle détection automatique plutôt que celle déjà calculée
pendant la capture, et quatre groupes de tonalité — base du film (Dmin),
exposition du scan, modèle de film (fixe, affiché à titre indicatif
seulement — non réglable ici, c'est une seule et même courbe de réponse
appliquée à toutes les images quelle que soit la pellicule, pas un choix par
image ou par campagne), et modèle de papier (contraste, avec point
noir/compression douce sous un bouton **Avancé** dont l'état ouvert/fermé
persiste d'une image à l'autre). Chaque groupe démarre en **Auto** — son
propre interrupteur (étiqueté *Auto*, activé par défaut) passe en réglage
manuel quand on le désactive, sans toucher aux autres, et revient à
l'estimation automatique quand on le réactive.

#### Prélever la base du film

Décider la base du film (Dmin) à l'œil sur trois curseurs RVB est difficile
à faire correctement. Le bouton **Prélever sur l'image** à côté du groupe
Dmin arme un viseur en croix : cliquez n'importe où sur le négatif —
idéalement sur sa propre bordure non exposée — et les trois curseurs se
règlent sur la couleur réellement échantillonnée à cet endroit, le groupe
passant en réglage manuel. Affinez ensuite avec les curseurs si besoin.

Le rendu étant coûteux, l'aperçu ne se met à jour qu'une fois un changement
validé (curseur relâché ou poignée de recadrage relâchée, interrupteur
basculé, Entrée dans un champ, ou un prélèvement), jamais en continu pendant
le glissement — l'écran se verrouille avec un message de statut le temps de
ce rendu, mais la fenêtre elle-même reste réactive plutôt que de geler. Seul
le tout premier décodage RAW d'une image donnée est réellement long, et il
ne bloque jamais la navigation : passez à une autre image tout de suite, le
décodage continue discrètement en arrière-plan et n'atterrit sur cette image
que si vous la regardez encore une fois terminé. Revisiter une image déjà
ouverte plus tôt dans cette session d'écran, ou lui valider un nouveau
changement, réutilise ce décodage et ne relance que le calcul de tonalité,
bien moins coûteux — et une campagne déjà entièrement traitée n'a
généralement plus rien à décoder, ni même à détecter comme cadrage, du tout
: la capture elle-même a déjà fait les deux en arrière-plan, sur le même
bassin d'ouvriers qui rend le positif, si bien qu'ouvrir l'écran de réglage
pour elle affiche directement un aperçu prêt au lieu de redétecter le
cadrage depuis zéro. L'image suivante du filtre actif est aussi décodée
discrètement en arrière-plan pendant que vous regardez encore l'image
courante, si bien qu'elle est souvent déjà prête au moment de passer à la
suite.

Il n'y a pas d'étape « Confirmer » séparée : une image que vous avez
regardée compte comme revue dès que vous la quittez — en passant à une autre
image, ou en fermant l'écran — que vous ayez modifié quelque chose ou non.
Tout réglage réellement modifié (recadrage glissé, réglage de tonalité
changé) est appliqué et régénéré en arrière-plan à ce moment-là, le même
comportement que l'ajustement du cadre pendant la capture, et ne vous bloque
jamais pour passer à l'image suivante même si le rendu lui-même prend un
temps réel. Quitter une image que vous n'avez pas touchée est instantané —
rien n'est régénéré, seul le statut « revue » est enregistré, donc parcourir
une campagne déjà bonne pour la vérifier ne coûte rien par image. `Entrée`
applique toujours les réglages de l'image courante et passe directement à la
suivante du filtre actif, sans attendre que vous la quittiez vous-même —
pratique pour avancer vite sur un lot de vraies modifications. **Appliquer à
la sélection** (bouton, ou `Ctrl+Entrée`) copie les réglages de tonalité de
l'image courante vers toutes les autres images sélectionnées d'un coup —
utile pour toute une pellicule prise dans les mêmes conditions. Le Dmin est
exclu de cette propagation par défaut (cochez **Inclure Dmin** pour
l'inclure) : c'est une mesure physique propre à la bordure de ce négatif
précis, pas un choix esthétique à copier sans discernement sur toute une
sélection. Le cadrage n'est lui non plus jamais propagé — il est propre au
cadrage physique de chaque négatif, pas quelque chose à copier d'une image à
l'autre. Une confirmation indique combien d'images sont concernées avant
toute régénération.

`Ctrl+Z` / `Ctrl+Y` annulent et rétablissent le dernier réglage confirmé
ou la dernière propagation — jamais un glissement en cours — pour la
session d'écran courante (la pile n'est pas conservée en quittant
l'écran). `Échap` revient à l'écran projet. Un choix confirmé reste
valable même si l'image est retraitée plus tard (après une coupure, une
nouvelle tentative).

Le TIFF et le JPEG maîtres ne sont jamais affectés par tout cela — seul le
positif de lecture change.

## Exporter les résultats

**Campagne > Exporter les résultats…** copie des fichiers de la campagne
ouverte vers un disque ou un dossier, puis relit chaque fichier et le
compare à l'original. Cocher ce que l'on veut : **Résultats** (JPEG, TIFF,
vues assemblées ; cochés au départ) ou **Sauvegarde** (RAW, journaux...).
Pour sauvegarder toute une campagne, cocher aussi **RAW** et **Journaux et
fichiers de campagne**. Choisir **Destination (disque ou dossier)** et
cliquer sur **Exporter et vérifier**. Les fichiers manquants, différents ou
vides sont listés dans un rapport laissé à côté de la copie. Si le disque
est débranché, le rebrancher et cliquer de nouveau sur **Exporter et
vérifier** : la copie reprend et vérifie ce qui est déjà là. La campagne
n'est jamais modifiée. **RAW** comprend le dossier `UNNAMED/`. Une campagne
Livre n'a ni JPEG ni TIFF : cocher **RAW** et **Journaux et fichiers de
campagne**. Arrêter la capture avant. En ligne de commande :
`python -m scanassistant copy --project <campagne> --dest <dossier>` (tout
sauf **Rejetées** et **Sauvegardes**, RAW compris ; `--only` pour choisir).

## Conflits de noms

Si le nom que l'application s'apprête à attribuer existe déjà sur disque, la
capture se met en pause sur ce fichier (les prises suivantes s'accumulent en
attente) et un panneau apparaît. Le même panneau s'ouvre aussi si vous
renommez manuellement l'image courante (**Renommer l'image en cours…**/`N`)
vers un nom déjà utilisé :

- **1 - Renommer l'image en cours** : donner un autre nom au fichier entrant
  (ou en cours de renommage) (`<NAME>_BIS` par défaut) ; la ligne
  d'inventaire d'origine reste en attente.
- **2 - Remplacer l'existante** : déplacer tous les fichiers existants sous
  ce nom (RAW et exports, JPEG positif compris) vers `BACKUP/`, puis ingérer
  (ou renommer) le nouveau sous le nom d'origine.
- **3 - Renommer le fichier existant** : renommer les fichiers existants à
  la place (`<NAME>_OLD` par défaut) et ingérer (ou renommer) le nouveau
  sous le nom d'origine.

Rien n'est jamais écrasé silencieusement.

## Alertes, erreurs et reprise

Trois niveaux, jamais bloquants :

- **Info** — ligne de statut, disparaît après 5 secondes. Événements
  courants uniquement ; rien qui ne demande d'action de votre part.
- **Avertissement** — bandeau au-dessus de la ligne de statut, cliquable
  pour le détail ou fermable par le ×. N'interrompt rien (par exemple :
  outil de métadonnées introuvable, métadonnées impossibles à écrire dans
  un export (l'image elle-même est exportée, et le journal d'événements
  `METADATA/missing` donne la cause, pour pouvoir la réexporter),
  fichier résiduel impossible à nettoyer, file d'export qui grossit).
- **Critique** — bandeau rouge, le pipeline se met en pause (par exemple :
  disque presque plein, dossier devenu inaccessible). Les détections
  continuent de s'accumuler ; rien n'est perdu. Une fois la cause résolue,
  cliquez sur **Reprendre le traitement**. Si un autre programme a modifié
  le CSV d'inventaire, **Écraser le CSV avec l'état actuel** copie d'abord
  ce fichier dans `BACKUP/`, puis le remplace par l'état de l'application ;
  rien n'est écrasé si la copie échoue.
- Disque ou dossier absent, ou plus de place pour écrire : le bandeau nomme le
  dossier. Rebranchez-le ou libérez de la place ; la prise reprend seule. Ce
  qui n'a pas pu être écrit est gardé en mémoire en attendant : laissez
  l'application ouverte.
- Pour garder vos propres modifications de l'inventaire, utilisez **Campagne >
  CSV > Recharger** : les statuts pas encore écrits sont ajoutés à votre
  fichier, après une copie dans `BACKUP/`.

Une campagne ouverte sur un autre ordinateur affiche sur l'écran projet
**Campagne restée ouverte sur <poste>. Vérifiez qu'elle y est fermée avant la
prise de vue.**

Si l'application a été fermée brutalement (crash, coupure), la réouverture
de la campagne affiche un court rapport de reprise : l'image en cours est
finalisée, les fichiers temporaires orphelins sont nettoyés, et tout export
inachevé est remis en file — automatiquement, rien à refaire à la main. Une
ligne de journal tronquée par la coupure est ignorée. Si le bandeau indique
**Reprise incomplète**, vérifiez la dernière image, puis **Campagne >
Statistiques > Vérifier les fichiers**.

Un `state.json` abîmé est mis de côté et refait : vérifiez la dernière
photo. Une campagne dont les fichiers ne peuvent être lus ou écrits n'est pas
ouverte, et le message dit pourquoi. Un bandeau **Copie inachevée gardée**
nomme un fichier de `RAW/` dont l'original a disparu : vérifiez cette photo.

Si l'application se ferme brutalement, un rapport de plantage,
`faulthandler.log`, est écrit dans le dossier des journaux de l'application,
à côté de `debug.log`.

Une fermeture normale pendant que des exports sont encore en cours affiche
un petit panneau « Fermeture : N export(s) en cours… » plutôt que de geler
la fenêtre — patientez, ou cliquez sur **Quitter sans attendre** pour fermer
immédiatement (ces exports reprennent automatiquement à la prochaine
ouverture de la campagne, comme après un crash). Ce comportement se règle
dans **Fichier > Préférences… > Traitement**.

Un réglage de positif modifié juste avant de fermer est enregistré. Si un
positif est encore en cours d'écriture, la campagne reste verrouillée jusqu'à
ce qu'il soit terminé : la rouvrir aussitôt peut la signaler déjà ouverte.
Attendez quelques secondes et recommencez.

## Statistiques et complétude

**Campagne > Statistiques…** (aussi disponible hors capture, dès qu'une
campagne a des entrées) affiche les totaux, le nombre d'images faites, en
attente, rejetées ou en erreur, et une vérification (bouton **Vérifier les
fichiers**) : pour chaque ligne marquée faite, elle confirme que le RAW
renommé et chaque export attendu existent bien sur disque, liste ce qui
manque, et peut régénérer la sélection en une action.

## Configuration

Les réglages de campagne sont stockés dans `campaign.json`, à l'intérieur
du dossier de campagne, et se modifient depuis l'écran projet — aucune
édition manuelle n'est nécessaire.

Les préférences propres à la machine se règlent depuis **Fichier >
Préférences…** (désactivé pendant la capture, comme la plupart des menus),
appliquées et enregistrées dès le changement :

- **Général** : rouvrir la dernière campagne au démarrage, et **Langue**
  (**Français**, par défaut, ou **English**), appliquée au redémarrage.
- **Traitement** : le chemin d'exiftool (avec un bouton parcourir/tester),
  si la fermeture attend les exports en cours, la longueur maximale d'un nom
  de négatif acceptée à l'import d'un nouveau CSV, et le nombre d'ouvriers
  dédiés au moteur positif en domaine de densité pendant la capture (voir
  [Réglage des positifs](#réglage-des-positifs)).
- **Seuils** : les seuils d'espace disque (avertissement/critique) et le
  seuil d'alerte précoce de la file d'export.
- **Mises à jour** : la vérification automatique au démarrage, volontaire
  (voir [Mise à jour](README.md#mise-à-jour) dans le README), et un bouton
  de vérification manuelle.
- **Appareil** : active la capture tethered (voir [Capture
  tethered](#capture-tethered-live-view-et-déclenchement-à-distance)
  ci-dessus) et règle le symbole de centrage et les rotations du live view.
  Désactivé par défaut ; la capture tethered prend effet au prochain
  démarrage.
- **Raccourcis** : tous les raccourcis reconfigurables (voir plus haut),
  avec réinitialisation individuelle ou globale.

**Exporter les réglages…**/**Importer des réglages…**, en bas de cette
fenêtre, sauvegardent ou rechargent l'ensemble du fichier (raccourcis
reconfigurés compris) en JSON — pratique pour reporter ses réglages sur une
autre machine ou garder une sauvegarde avant d'expérimenter. Une valeur
invalide du fichier revient à son défaut, et l'original est gardé sous
`config.json.invalid.bak`. Tout ceci vit aussi dans un simple fichier JSON
géré par l'OS (`platformdirs` — par exemple
`~/.config/scanassistant/config.json` sous Linux), pour qui préfère l'éditer
directement.
