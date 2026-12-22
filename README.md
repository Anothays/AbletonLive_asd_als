# Ableton Live : lire et écrire les `.asd` et les `.als`

- **`.asd`** : lire et modifier l'analyse et les réglages par défaut d'un sample.
- **`.als`** : créer un Set, ou compléter un Set existant, à partir d'une liste de fichiers audio.
- **Projet** : créer le dossier complet d'un nouveau Set, avec une copie des samples.

Python ≥ 3.10, sans dépendance. `build` et `project` utilisent `afinfo` et nécessitent donc macOS.
Projet non officiel, établi par observation de fichiers de **Live 11.1.5**.

## Utilisation

```bash
# .asd : positions en secondes
python3 -m asd show  "sample.mp3.asd"                      # --json pour le détail
python3 -m asd set   "sample.mp3.asd" --start 12.5 --end 60
python3 -m asd set   "sample.mp3.asd" --tempo 124.94 --loop 60 75 --gain -3 --transpose 2
python3 -m asd check "dossier/"                            # lecture + réécriture identique

# .als : un clip par fichier, en vue Session
python3 -m asd build "nouveau.als" a.mp3 b.wav
python3 -m asd build "nouveau.als" @liste.txt              # un chemin par ligne
python3 -m asd build "complété.als" --base "existant.als" a.mp3 b.wav

# projet complet : « Mon Set Project », prêt à ouvrir
python3 -m asd project "Mon Set" a.mp3 b.wav --into "dossier parent"

python3 -m unittest
```

- `set` modifie le fichier sur place et conserve l'original dans `*.asd.bak` (`-o` pour écrire ailleurs).
- `build` ne remplace jamais un fichier. Les clips vont sur la première piste audio, à la suite des
  clips présents ; des scènes sont ajoutées au besoin. Si un `.asd` accompagne l'audio, ses réglages
  sont repris, comme le fait Live à l'import.
- `project` suit les mêmes règles, copie l'audio et les `.asd` dans le projet, et ne laisse rien
  derrière lui en cas d'échec.

## À savoir

- Un `.asd` ne sert qu'aux **nouveaux** clips. Un clip déjà présent dans un Set est décrit par le `.als`.
- Un `.asd` peut ne contenir que l'analyse : `set` le refuse tant qu'aucun réglage n'a été enregistré
  avec le bouton « Save Default Clip » de Live.
- Tout fichier d'une autre version, ou qui ne serait pas réécrit à l'octet près, est refusé.

## Format `.asd`

Little-endian, ni chiffré, ni compressé, sans somme de contrôle.

| Bloc | Contenu |
| --- | --- |
| Signature | `06 49` |
| Repères | nombre (u32) puis positions en échantillons (u32), de 0 à la longueur du sample |
| Réservé | 12 octets constants, puis `2 × canaux` (u32) et autant d'octets nuls ; rôle inconnu |
| Drapeau | 1 octet : `1` si des réglages de clip sont enregistrés |
| Conteneur | `AB 1E 56 78`, version (u8 + i32), classe racine `SampleData`, schéma, valeurs |

Le **schéma** liste chaque classe : `00`, nom (longueur sur 1 octet, ASCII), nombre de champs (i32),
puis pour chaque champ son nom (longueur i32, UTF-16) et son type. L'ordre des classes varie d'un
fichier à l'autre : il faut lire le schéma, jamais viser un offset fixe.

| Code | Type | Code | Type |
| --- | --- | --- | --- |
| `00` + nom | objet (`00 00` = nul) | `17` | float64 |
| `10` | booléen | `32` | tableau de float16 |
| `11` | int32 | `35` | tableau d'int32 |
| `12` | float32 | `40` | tableau de float32 |
| `14` | texte UTF-16 | | |

Une classe dont le nombre de champs est négatif est un conteneur :

- `-1`, liste : prochain identifiant libre (et non une longueur), puis `classe, identifiant, valeur`
  répétés jusqu'à un objet nul ;
- `-3`, tableau : nombre d'éléments, classe donnée une seule fois, puis les valeurs.

| Champ de `SampleData` | Sens |
| --- | --- |
| `LoopStart`, `LoopEnd` | bornes de la boucle si `LoopOn`, sinon début et fin du clip |
| `SampleOffset` | départ de lecture, relatif à `LoopStart` (toujours 0 sans boucle) |
| `OutMarker` | repère de fin |
| `HiddenLoopStart`, `HiddenLoopEnd` | bornes de boucle mémorisées (déduit) |
| `IsWarped`, `WarpMode`, `WarpMarkers` | warp ; chaque repère associe `SecTime` et `BeatTime` |
| `SampleVolume` | gain linéaire (1.0 = 0 dB) |
| `PitchCoarse`, `PitchFine` | transposition en demi-tons et centièmes |
| `OnSets` | transitoires (échantillons), énergies, tempo estimé (`InitialBPM`) |
| `OverView` | forme d'onde : min et max par canal, blocs de 128 échantillons, ×128 par niveau |

Les positions sont en **beats** si `IsWarped`, en **secondes** sinon. Exception observée : des
samples d'usine non warpés (surtout des previews), stockés en beats.

## Format `.als`

XML compressé en gzip. Un clip Session se trouve dans
`LiveSet/Tracks/AudioTrack/DeviceChain/MainSequencer/ClipSlotList/ClipSlot/ClipSlot/Value/AudioClip`.
Les réglages portent les mêmes noms que dans le `.asd`, sauf `SampleOffset` → `Loop/StartRelative` et
`ColorIndex` → `Color`.

Règles respectées par les 20 Sets fournis avec Live 11, et contrôlées avant chaque écriture :

- chaque piste a autant d'emplacements que le Set a de scènes (aucun pour les retours et les groupes) ;
- les identifiants `Pointee` et `*Target` sont uniques et inférieurs à `NextPointeeId` ;
- pas d'identifiant en double dans une même liste.

`OriginalCrc` est le CRC-16 (polynôme `0x8005`, valeur initiale 0) des 16 384 premiers octets du fichier.

## Dossier de projet

| Élément | Rôle |
| --- | --- |
| `Ableton Project Info/` | dossier vide ; sa présence fait du dossier parent un projet |
| `Samples/Imported/` | copies de l'audio, référencées par un chemin relatif au projet (`RelativePathType` 3) |
| `Backup/` | créé par Live quand un Set existant est réenregistré ; non généré |
| `Icon` | icône du Finder, facultative ; non générée |

## Validation

- `.asd` : 4600 fichiers relus puis réécrits à l'identique ; forme d'onde comparée à l'audio de deux WAV
  (écart maximal 0,0005) ; fichiers modifiés importés correctement dans Live 11.1.5.
- `.als` : clips comparés champ par champ à ceux que Live crée pour les mêmes fichiers ; `OriginalCrc`
  exact sur 546 références ; Set généré ouvert correctement dans Live 11.1.5.
- Non vérifié : ouverture dans Live d'un dossier créé par `project`, et toute autre version de Live.
