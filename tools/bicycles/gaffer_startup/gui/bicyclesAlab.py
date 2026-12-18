# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

# Gaffer GUI startup for ./gaffer.sh : when the ALab fur script opens, its
# Catalogue is selected and focused so the Viewer shows the renders, and with
# BICYCLES_GAFFER_START=1 the interactive Bicycles render starts by itself.

import os

import Gaffer
import GafferScene
import GafferUI

def __showCatalogue( script ) :

	if "Catalogue" not in script or "InteractiveRender" not in script :
		return False
	script.selection().clear()
	script.selection().add( script["Catalogue"] )
	# The Viewer shows the focus node.
	script.setFocus( script["Catalogue"] )
	if os.environ.get( "BICYCLES_GAFFER_START" ) == "1" :
		script["InteractiveRender"]["state"].setValue( GafferScene.InteractiveRender.State.Running )
	return False

def __scriptAdded( container, script ) :

	GafferUI.EventLoop.addIdleCallback( lambda : __showCatalogue( script ) )

application.root()["scripts"].childAddedSignal().connect( __scriptAdded )
