# -*- coding: utf-8 -*-
"""Génération paramétrique de queues d'aronde (dovetail) en PartDesign.

Utilisation
-----------
Lancer la macro : elle demande le nom de la queue d'aronde (utilisé pour
nommer le VarSet et les deux sketchs) et son angle d'orientation (0° par
défaut = vers le haut, 180° = vers le bas — appliqué aux deux sketchs via
AttachmentOffset, rotation autour de l'axe normal au plan support), détermine
le Body cible (choix par dialogue si le document en contient plusieurs), puis
le plan support (présélection d'une face plane ou d'un plan datum si
disponible, sinon choix parmi les plans standards du Body — à la manière du
bouton natif de création de sketch).

À VALIDER DANS FREECAD
-----------------------
- Chaque sketch doit conserver exactement 2 degrés de liberté (translation
  du profil entier) — comportement voulu, pas une régression.
- Le sélecteur de plan est une version simplifiée du dialogue natif FreeCAD
  (TaskDlgSetupSketch, non exposé simplement en script) : il respecte une
  présélection existante, sinon propose uniquement les 3 plans standards du
  Body — pas de sélection interactive de face dans la vue 3D.
"""

import math

import FreeCAD as App
import FreeCADGui as Gui
import Part
import Sketcher
from typing import Any, Optional

try:
    from PySide6 import QtWidgets as _QtWidgets
except ImportError:
    try:
        from PySide2 import QtWidgets as _QtWidgets
    except ImportError:
        # Compatibilité FreeCAD ancien (Qt4-style) : QInputDialog/QLineEdit
        # vivent alors dans QtGui, pas QtWidgets.
        from PySide import QtGui as _QtWidgets


# --- Constantes de configuration -------------------------------------------

DEFAULT_DOVETAIL_NAME: str = 'dovetail1'

STANDARD_PLANE_ROLES: list = ['XY_Plane', 'XZ_Plane', 'YZ_Plane']

# Fraction de la longueur du segment utilisée pour situer le point passé à
# fillet() à partir du coin : l'API attend un point sur chaque courbe pour
# identifier les portions à conserver, et refuse deux points identiques
# (donc jamais le sommet exact).
NEAR_CORNER_FRACTION: float = 0.15


# Propriétés d'entrée du VarSet : (nom, groupe, valeur par défaut).
INPUT_PROPERTIES: list = [
    ('baseWidth', 'input', '8.5 mm'),
    ('clearance', 'input', '0.5 mm'),
    ('height', 'input', '10 mm'),
    ('topWidth', 'input', '20 mm'),
    ('filetRadius', 'input', '0.5 mm'),
]

# Propriétés calculées du VarSet : (nom, expression).
# Les variantes 'hole*' décrivent la contrepartie femelle, élargie du jeu.
COMPUTED_PROPERTIES: list = [
    ('horizIncrement',      'clearance * (sqrt(4 * height * height + pow(baseWidth - topWidth; 2)) + abs(baseWidth - topWidth)) / height'),
    ('holeBaseWidth',       'baseWidth + horizIncrement'),
    ('holeTopWidth',        'topWidth + horizIncrement'),
    ('holeHeight',          'height'),
    ('baseFiletRadius',     'filetRadius + clearance'),
    ('topFiletRadius',      'filetRadius'),
    ('holeTopFiletRadius',  'filetRadius + clearance'),
    ('holeBaseFiletRadius', 'filetRadius'),
]


# --- Sélection du Body et du plan support -----------------------------------

def getTargetBody(doc: Any) -> Optional[Any]:
    """Retourne le PartDesign::Body cible.

    doc : App::Document
    Retourne : PartDesign::Body | None (aucun Body, ou choix annulé)

    S'il n'y a qu'un seul Body, le retourne directement. S'il y en a
    plusieurs, affiche un dialogue de choix.
    """
    bodies = [obj for obj in doc.Objects if obj.isDerivedFrom('PartDesign::Body')]
    if not bodies:
        App.Console.PrintError("Aucun PartDesign::Body dans le document.\n")
        return None
    if len(bodies) == 1:
        return bodies[0]
    return chooseBodyDialog(bodies)


def chooseBodyDialog(bodies: list) -> Optional[Any]:
    """Affiche un choix parmi plusieurs PartDesign::Body.

    bodies : liste de PartDesign::Body (au moins 2)
    Retourne : PartDesign::Body | None si l'utilisateur annule
    """
    labels = [b.Label for b in bodies]
    choice, ok = _QtWidgets.QInputDialog.getItem(
        None, 'Body cible',
        'Plusieurs Body existent : choisir celui dans lequel créer les sketchs :',
        labels, 0, False)
    if not ok:
        return None
    return bodies[labels.index(choice)]


def getPreselectedSupport(body: Any) -> Optional[tuple]:
    """Retourne (obj, subElementName) si une face plane ou un plan datum est
    déjà sélectionné, sinon None.

    body : PartDesign::Body
    Retourne : tuple(Any, str) | None

    Reproduit le comportement du bouton natif « Créer un sketch » : une
    présélection valide est utilisée directement, sans dialogue.
    """
    selection = Gui.Selection.getSelectionEx()
    if len(selection) != 1:
        return None
    item = selection[0]

    if len(item.SubElementNames) == 1:
        subName = item.SubElementNames[0]
        if subName.startswith('Face'):
            subObject = item.SubObjects[0]
            if isinstance(subObject, Part.Face) and isinstance(
                    subObject.Surface, Part.Plane):
                return item.Object, subName
        return None

    if not item.SubElementNames and item.Object.isDerivedFrom('App::Plane'):
        return item.Object, ''

    return None


def choosePlaneDialog(body: Any) -> Optional[tuple]:
    """Affiche un choix parmi les 3 plans standards du Body.

    body : PartDesign::Body
    Retourne : tuple(App::Plane, '') | None si l'utilisateur annule
    """
    choice, ok = _QtWidgets.QInputDialog.getItem(
        None, 'Plan du sketch', 'Choisir le plan support :',
        STANDARD_PLANE_ROLES, 1, False)  # XZ_Plane présélectionné
    if not ok:
        return None

    for feature in body.Origin.OriginFeatures:
        if getattr(feature, 'Role', None) == choice:
            return feature, ''

    App.Console.PrintError(f"Plan '{choice}' introuvable dans le Body.\n")
    return None


def getSupportPlane(body: Any) -> Optional[tuple]:
    """Détermine le plan support : présélection sinon dialogue de choix.

    body : PartDesign::Body
    Retourne : tuple(Any, str) | None si l'utilisateur annule
    """
    preselected = getPreselectedSupport(body)
    if preselected is not None:
        return preselected
    return choosePlaneDialog(body)


def _execDialog(dialog: Any) -> int:
    """Exécute un QDialog modal, compatible Qt4/5/6 (exec vs exec_)."""
    if hasattr(dialog, 'exec'):
        return dialog.exec()
    return dialog.exec_()


def askDovetailParameters() -> Optional[tuple]:
    """Demande le nom de la queue d'aronde et son angle d'orientation.

    Retourne : tuple(str, float) — (nom, angle en degrés) | None si annulé
    ou si le nom est laissé vide

    L'angle pivote les deux sketchs autour de l'axe normal à leur plan
    (via AttachmentOffset) : 0° oriente la queue vers le haut (par
    défaut), 180° vers le bas.
    """
    dialog = _QtWidgets.QDialog()
    dialog.setWindowTitle("Queue d'aronde")
    layout = _QtWidgets.QFormLayout(dialog)

    nameEdit = _QtWidgets.QLineEdit(DEFAULT_DOVETAIL_NAME)
    layout.addRow('Nom :', nameEdit)

    angleSpin = _QtWidgets.QDoubleSpinBox()
    angleSpin.setRange(-360.0, 360.0)
    angleSpin.setDecimals(1)
    angleSpin.setSuffix(' °')
    angleSpin.setValue(0.0)
    layout.addRow('Angle :', angleSpin)

    buttons = _QtWidgets.QDialogButtonBox(
        _QtWidgets.QDialogButtonBox.Ok | _QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)

    if _execDialog(dialog) != _QtWidgets.QDialog.Accepted:
        return None

    name = nameEdit.text().strip()
    if not name:
        return None
    return name, angleSpin.value()


# --- Constructeur ------------------------------------------------------------

class DovetailBuilder:
    """Construit le VarSet et les deux sketchs (Pad/Pocket) d'une queue
    d'aronde paramétrique, sur un plan support donné.
    """

    def __init__(self, doc: Any, body: Any, supportPlane: tuple,
                dovetailName: str, angle: float = 0.0) -> None:
        """
        doc          : App::Document
        body         : PartDesign::Body cible
        supportPlane : tuple(Any, str) — (objet, nom de sous-élément) du
                       plan support des sketchs
        dovetailName : nom de la queue d'aronde, préfixe du VarSet et des
                       sketchs
        angle        : orientation de la queue d'aronde (degrés), appliquée
                       aux deux sketchs via AttachmentOffset — rotation
                       autour de l'axe normal au plan support (0° = vers
                       le haut, 180° = vers le bas)
        """
        self.doc = doc
        self.body = body
        self.supportPlane = supportPlane
        self.dovetailName = dovetailName
        self.angle = angle
        self.varSetLabel = f'{dovetailName}VarSet'

    # --- API publique --------------------------------------------------

    def build(self) -> None:
        """Crée le VarSet puis les deux sketchs, dans une transaction unique."""
        self.doc.openTransaction(f"Queue d'aronde ({self.dovetailName})")
        try:
            varSet = self._getOrCreateVarSet()
            self.doc.recompute()  # résout les propriétés calculées avant lecture

            sketches = [self._createDovetailSketch(varSet, kind)
                       for kind in ('male', 'female')]
            self.doc.recompute()
            self.doc.commitTransaction()
            labels = ', '.join(s.Label for s in sketches)
            App.Console.PrintMessage(f"Sketchs créés : {labels}.\n")
        except Exception:
            self.doc.abortTransaction()
            import traceback
            App.Console.PrintError(traceback.format_exc())

    # --- VarSet ----------------------------------------------------------

    def _getOrCreateVarSet(self) -> Any:
        """Retourne le VarSet des paramètres, en le créant s'il n'existe pas.

        Retourne : App::VarSet
        Récupère l'objet par son Label (jamais par un Name généré).
        """
        existing = self.doc.getObjectsByLabel(self.varSetLabel)
        if existing:
            return existing[0]

        varSet = self.doc.addObject('App::VarSet', 'VarSet')
        varSet.Label = self.varSetLabel

        for name, group, value in INPUT_PROPERTIES:
            varSet.addProperty('App::PropertyLength', name, group, '')
            setattr(varSet, name, value)

        for name, expression in COMPUTED_PROPERTIES:
            varSet.addProperty('App::PropertyLength', name, 'computed', '')
            varSet.setExpression(name, expression)

        return varSet

    @staticmethod
    def _mmValue(varSet: Any, varName: str) -> float:
        """Lit une propriété App::PropertyLength du VarSet, convertie en mm."""
        return varSet.getPropertyByName(varName).getValueAs('mm').Value

    # --- Aides à la construction des sketchs ------------------------------

    def _addNamedDimension(self, sketch: Any, constraint: Any, name: str,
                          exprVar: str = '') -> None:
        """Ajoute une contrainte dimensionnelle, la nomme et la lie au VarSet.

        sketch    : Sketcher::SketchObject
        constraint: Sketcher.Constraint dimensionnel
        name      : nom de la contrainte (doit être unique dans le sketch —
                    deux congés symétriques liés à la même variable ne
                    peuvent donc pas partager un nom, ex.
                    'topFiletRadiusL'/'...R')
        exprVar   : propriété du VarSet référencée par l'expression ; si
                    vide, identique à `name`
        """
        exprVar = exprVar or name
        index = sketch.addConstraint(constraint)
        sketch.setExpression(f'Constraints[{index}]',
                             f'<<{self.varSetLabel}>>.{exprVar}')
        sketch.renameConstraint(index, name)

    @staticmethod
    def _addFixedDimension(sketch: Any, constraint: Any, name: str) -> int:
        """Ajoute une contrainte dimensionnelle fixe (non liée au VarSet).

        Retourne : index de la contrainte
        """
        index = sketch.addConstraint(constraint)
        sketch.renameConstraint(index, name)
        return index

    def _addFilletBound(self, sketch: Any, geoId1: int, corner: Any,
                        otherEnd1: Any, geoId2: int, otherEnd2: Any,
                        radiusInit: float, name: str, exprVar: str = '',
                        pinTo: tuple = None) -> None:
        """Crée un congé entre deux segments, lie son rayon au VarSet, et
        épingle le point virtuel du coin au trapèze de construction.

        sketch      : Sketcher::SketchObject
        geoId1/2    : identifiants des deux segments partageant le coin
        corner      : App.Vector du sommet commun aux deux segments
        otherEnd1/2 : App.Vector de l'autre extrémité de chaque segment
                      (sert uniquement à déterminer la direction vers
                      laquelle s'éloigner du coin, cf. NEAR_CORNER_FRACTION)
        radiusInit  : rayon initial (mm), avant application de l'expression
        name        : nom (unique) de la contrainte Radius créée
        exprVar     : propriété du VarSet référencée ; si vide, identique
                      à `name`
        pinTo       : (geoId, pos) du sommet du trapèze de construction
                      auquel épingler le point virtuel du congé
                      (Coincident) — sans ce lien, le profil réel n'est
                      plus rattaché aux cotes du trapèze de construction
        """
        point1 = corner + (otherEnd1 - corner) * NEAR_CORNER_FRACTION
        point2 = corner + (otherEnd2 - corner) * NEAR_CORNER_FRACTION
        sketch.fillet(geoId1, geoId2, point1, point2,
                      radiusInit, True, True, False)
        # fillet() ajoute deux géométries : l'arc, PUIS un point virtuel qui
        # préserve les contraintes/cotes attachées à l'ancien coin vif.
        # L'arc est donc l'avant-dernière entité, le point virtuel la
        # dernière.
        arcId = len(sketch.Geometry) - 2
        pointId = len(sketch.Geometry) - 1
        self._addNamedDimension(
            sketch, Sketcher.Constraint('Radius', arcId, radiusInit),
            name, exprVar)
        if pinTo is not None:
            pinGeoId, pinPos = pinTo
            sketch.addConstraint(
                Sketcher.Constraint('Coincident', pointId, 1, pinGeoId, pinPos))

    @staticmethod
    def _makeArc(center: Any, radius: float, startAngle: float,
                endAngle: float) -> Any:
        """Construit un Part.ArcOfCircle dans le plan du sketch.

        center     : App.Vector du centre
        radius     : rayon (mm)
        startAngle : angle de départ (radians, sens trigonométrique)
        endAngle   : angle de fin — doit être supérieur à startAngle
                     (l'arc est parcouru en sens trigonométrique de start
                     vers end)
        Retourne : Part.ArcOfCircle
        """
        circle = Part.Circle(center, App.Vector(0, 0, 1), radius)
        return Part.ArcOfCircle(circle, startAngle, endAngle)

    def _addConstructionTrapezoid(self, sketch: Any, topWidth: float,
                                  baseWidth: float, height: float,
                                  topWidthVar: str, baseWidthVar: str,
                                  heightVar: str) -> tuple:
        """Crée le trapèze de référence (construction), coté et lié au VarSet.

        sketch  : Sketcher::SketchObject
        topWidth, baseWidth, height : cotes initiales (mm)
        *Var    : noms des propriétés du VarSet à lier à chaque cote
        Retourne : (top, slantR, base, slantL), les GeoId des 4 segments

        Base à y=0, sommet à y=height, centré sur x=0 — mais aucune
        contrainte ne fixe cette position dans le plan (ni symétrie, ni
        ancrage sur un axe) : il reste volontairement 2 degrés de liberté
        de translation, à fixer par l'utilisateur de la macro lors du
        positionnement du sketch.
        """
        p0 = App.Vector(-topWidth / 2.0, height, 0)
        p1 = App.Vector(topWidth / 2.0, height, 0)
        p2 = App.Vector(baseWidth / 2.0, 0, 0)
        p3 = App.Vector(-baseWidth / 2.0, 0, 0)

        top = sketch.addGeometry(Part.LineSegment(p0, p1), True)
        slantR = sketch.addGeometry(Part.LineSegment(p1, p2), True)
        base = sketch.addGeometry(Part.LineSegment(p2, p3), True)
        slantL = sketch.addGeometry(Part.LineSegment(p3, p0), True)

        sketch.addConstraint(Sketcher.Constraint('Coincident', top, 2, slantR, 1))
        sketch.addConstraint(Sketcher.Constraint('Coincident', slantR, 2, base, 1))
        sketch.addConstraint(Sketcher.Constraint('Coincident', base, 2, slantL, 1))
        sketch.addConstraint(Sketcher.Constraint('Coincident', slantL, 2, top, 1))

        sketch.addConstraint(Sketcher.Constraint('Horizontal', top))
        sketch.addConstraint(Sketcher.Constraint('Horizontal', base))
        sketch.addConstraint(Sketcher.Constraint('Equal', slantL, slantR))

        self._addNamedDimension(
            sketch, Sketcher.Constraint('DistanceX', top, 1, top, 2, topWidth),
            topWidthVar)
        self._addNamedDimension(
            sketch, Sketcher.Constraint('DistanceX', base, 2, base, 1, baseWidth),
            baseWidthVar)
        self._addNamedDimension(
            sketch, Sketcher.Constraint('Distance', base, 1, top, height),
            heightVar)

        return top, slantR, base, slantL

    @staticmethod
    def _slantGeometry(topWidth: float, baseWidth: float, height: float,
                       filletRadius: float) -> tuple:
        """Calcule l'angle des flancs et le rognage des congés de base.

        Retourne : (slantAngle, trim) —
        slantAngle : angle du flanc sur l'horizontale (radians)
        trim       : distance du coin nominal au point de tangence du
                     congé de base, le long de chaque droite
                     (= r / tan(slantAngle / 2), les deux rais du coin en
                     épingle formant un angle égal à slantAngle)
        """
        slantAngle = math.atan2(height, (topWidth - baseWidth) / 2.0)
        trim = filletRadius / math.tan(slantAngle / 2.0)
        return slantAngle, trim

    # --- Profil trapézoïdal (commun au mâle et à la femelle) ---------------

    def _buildTrapezoidProfile(self, sketch: Any, varSet: Any,
                               topWidthVar: str, baseWidthVar: str,
                               heightVar: str, topFiletVar: str,
                               baseFiletVar: str) -> None:
        """Construit le profil trapézoïdal à 4 coins congés, fidèle à
        skDovetailPad / skDovetailPocket.

        sketch      : Sketcher::SketchObject (vide, déjà mappé)
        varSet      : App::VarSet des paramètres
        *Var        : noms des propriétés du VarSet pilotant chaque
                      cote/rayon — mâle et femelle partagent exactement la
                      même topologie depuis la mise à jour du sketch de
                      référence (suppression du dégagement en palier côté
                      mâle) ; seuls ces noms diffèrent entre les deux
                      appelants (`topWidth` vs `holeTopWidth`, etc.)

        Coins hauts : congés classiques (fillet). Bas : l'arête de base
        est colinéaire à la base du trapèze de construction et la dépasse
        de `trim` de chaque côté ; des arcs en crochet raccordent
        tangentiellement les flancs à la base en contournant les coins
        nominaux par l'extérieur. Ces arcs ne peuvent pas passer par
        fillet() (il rognerait la base du mauvais côté) : ils sont créés
        directement à leur position finale calculée (centre et angles),
        pour que les tangences par extrémités verrouillent la bonne
        orientation.
        """
        topWidth = self._mmValue(varSet, topWidthVar)
        baseWidth = self._mmValue(varSet, baseWidthVar)
        height = self._mmValue(varSet, heightVar)
        topFiletRadius = self._mmValue(varSet, topFiletVar)
        baseFiletRadius = self._mmValue(varSet, baseFiletVar)

        consTop, consSlantR, consBase, consSlantL = self._addConstructionTrapezoid(
            sketch, topWidth, baseWidth, height,
            topWidthVar, baseWidthVar, heightVar)

        halfTop = topWidth / 2.0
        halfBase = baseWidth / 2.0
        slantAngle, trim = self._slantGeometry(topWidth, baseWidth, height,
                                               baseFiletRadius)

        p0 = App.Vector(-halfTop, height, 0)
        p1 = App.Vector(halfTop, height, 0)
        # Extrémités basses des flancs : d'emblée au point de tangence
        # final avec l'arc de coin (coin nominal + trim le long du flanc).
        tangentR = App.Vector(halfBase + trim * math.cos(slantAngle),
                              trim * math.sin(slantAngle), 0)
        tangentL = App.Vector(-tangentR.x, tangentR.y, 0)

        top = sketch.addGeometry(Part.LineSegment(p0, p1), False)
        slantR = sketch.addGeometry(Part.LineSegment(p1, tangentR), False)
        slantL = sketch.addGeometry(Part.LineSegment(tangentL, p0), False)

        # Seuls les coins hauts sont joints (pour fillet) ; le bas des
        # flancs reste libre, il sera raccordé aux arcs par tangences
        # d'extrémités.
        sketch.addConstraint(Sketcher.Constraint('Coincident', top, 2, slantR, 1))
        sketch.addConstraint(Sketcher.Constraint('Coincident', slantL, 2, top, 1))

        self._addFilletBound(sketch, slantL, p0, tangentL, top, p1,
                             topFiletRadius, f'{topFiletVar}L', topFiletVar,
                             pinTo=(consTop, 1))
        self._addFilletBound(sketch, top, p1, p0, slantR, tangentR,
                             topFiletRadius, f'{topFiletVar}R', topFiletVar,
                             pinTo=(consTop, 2))

        # Arête de base : au niveau nominal, débordant de `trim` de chaque
        # côté.
        baseEndX = halfBase + trim
        base = sketch.addGeometry(
            Part.LineSegment(App.Vector(-baseEndX, 0, 0),
                             App.Vector(baseEndX, 0, 0)), False)
        # Tangent entre deux droites = colinéarité ; ancre la base réelle
        # sur la base du trapèze de construction (position ET direction).
        sketch.addConstraint(Sketcher.Constraint('Tangent', base, consBase))

        # Arcs en crochet des coins bas, à leur position finale exacte :
        # centre au-dessus de l'extrémité de la base, tangents au flanc et
        # à la base.
        centerR = App.Vector(baseEndX, baseFiletRadius, 0)
        centerL = App.Vector(-baseEndX, baseFiletRadius, 0)
        arcBR = sketch.addGeometry(
            self._makeArc(centerR, baseFiletRadius,
                         slantAngle + math.pi / 2.0, 3.0 * math.pi / 2.0),
            False)
        arcBL = sketch.addGeometry(
            self._makeArc(centerL, baseFiletRadius,
                         -math.pi / 2.0, math.pi / 2.0 - slantAngle),
            False)

        # Tangences par extrémités (impliquent la coïncidence des points).
        sketch.addConstraint(Sketcher.Constraint('Tangent', slantR, 2, arcBR, 1))
        sketch.addConstraint(Sketcher.Constraint('Tangent', base, 2, arcBR, 2))
        sketch.addConstraint(Sketcher.Constraint('Tangent', base, 1, arcBL, 1))
        sketch.addConstraint(Sketcher.Constraint('Tangent', slantL, 1, arcBL, 2))

        self._addNamedDimension(
            sketch, Sketcher.Constraint('Radius', arcBR, baseFiletRadius),
            f'{baseFiletVar}R', baseFiletVar)
        self._addNamedDimension(
            sketch, Sketcher.Constraint('Radius', arcBL, baseFiletRadius),
            f'{baseFiletVar}L', baseFiletVar)

        # Points de construction aux coins bas nominaux : forcent chaque
        # flanc (prolongé) à passer par le sommet du trapèze de
        # construction — même rôle que les points virtuels des congés
        # hauts.
        ptBR = sketch.addGeometry(Part.Point(App.Vector(halfBase, 0, 0)), True)
        sketch.addConstraint(
            Sketcher.Constraint('Coincident', ptBR, 1, consSlantR, 2))
        sketch.addConstraint(
            Sketcher.Constraint('PointOnObject', ptBR, 1, slantR))
        ptBL = sketch.addGeometry(Part.Point(App.Vector(-halfBase, 0, 0)), True)
        sketch.addConstraint(
            Sketcher.Constraint('Coincident', ptBL, 1, consBase, 2))
        sketch.addConstraint(
            Sketcher.Constraint('PointOnObject', ptBL, 1, slantL))

    def _buildFemaleProfile(self, sketch: Any, varSet: Any) -> None:
        """Construit le profil femelle (Pocket). Cf. _buildTrapezoidProfile."""
        self._buildTrapezoidProfile(
            sketch, varSet, 'holeTopWidth', 'holeBaseWidth', 'holeHeight',
            'holeTopFiletRadius', 'holeBaseFiletRadius')

    def _buildMaleProfile(self, sketch: Any, varSet: Any) -> None:
        """Construit le profil mâle (Pad). Cf. _buildTrapezoidProfile."""
        self._buildTrapezoidProfile(
            sketch, varSet, 'topWidth', 'baseWidth', 'height',
            'topFiletRadius', 'baseFiletRadius')

    # --- Création des sketchs ---------------------------------------------

    def _createDovetailSketch(self, varSet: Any, kind: str) -> Any:
        """Crée le sketch de queue d'aronde mappé sur le plan support.

        varSet : App::VarSet des paramètres
        kind   : 'male' (Pad) | 'female' (Pocket)
        Retourne : Sketcher::SketchObject

        Un recompute est nécessaire après le mapping, avant d'ajouter la
        géométrie.
        """
        suffix = 'Pad' if kind == 'male' else 'Pocket'
        sketch = self.body.newObject('Sketcher::SketchObject', 'Sketch')
        # Met la première lettre de dovetailName en majuscule
        # Note: on ne peut pas utiliser ici capitalize() car on veut conserver les majuscules des autres lettres (ex. "dovetailOne" -> "DovetailOne", pas "Dovetailone").
        capitalizedName = self.dovetailName[0].upper() + self.dovetailName[1:]
        sketch.Label = f'sk{capitalizedName}{suffix}'
        sketch.AttachmentSupport = [self.supportPlane]
        sketch.MapMode = 'FlatFace'
        sketch.AttachmentOffset = App.Placement(
            App.Vector(0, 0, 0), App.Rotation(App.Vector(0, 0, 1), self.angle))
        self.doc.recompute()

        if kind == 'male':
            self._buildMaleProfile(sketch, varSet)
        else:
            self._buildFemaleProfile(sketch, varSet)

        return sketch


# --- Point d'entrée ---------------------------------------------------------

def main() -> None:
    """Point d'entrée de la macro : rassemble nom, Body et plan support,
    puis délègue la construction à DovetailBuilder."""
    doc = App.ActiveDocument
    if doc is None:
        App.Console.PrintError("Aucun document actif.\n")
        return

    parameters = askDovetailParameters()
    if parameters is None:
        App.Console.PrintMessage("Annulé.\n")
        return
    dovetailName, angle = parameters

    body = getTargetBody(doc)
    if body is None:
        return

    supportPlane = getSupportPlane(body)
    if supportPlane is None:
        App.Console.PrintMessage("Annulé.\n")
        return

    DovetailBuilder(doc, body, supportPlane, dovetailName, angle).build()


main()
