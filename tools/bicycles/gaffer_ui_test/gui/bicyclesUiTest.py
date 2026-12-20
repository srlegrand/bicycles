# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

# Gaffer GUI startup for ./gaffer.sh --test-ui : drives Gaffer's UI on the ALab
# fur script, as one would by hand, and checks it never hangs.
#   - The interactive Bicycles render is started, paused, started again, the
#     stoat moved and the render stopped and started while the fur is being
#     made, several times, from the UI thread as the UI's buttons do.
#   - The render runs until the Catalogue shows the stoat with its fur.
#   - The fur is given an empty groom : Bicycles renders the stoat without
#     fur and warns, and the warning shows in the InteractiveRender's
#     messages (the Node Editor's log and the Viewer's message badges). Given
#     its groom back, the fur comes back.
# A heartbeat on the UI thread measures how long the UI stops answering; a
# stall over BICYCLES_UI_MAX_STALL seconds (60 unless set) fails the test.
# Screenshots of the whole screen land in BICYCLES_UI_TEST_OUT, and a line
# per step in BICYCLES_UI_TEST_OUT/ui_test.log. Gaffer exits with 0 when every
# check passed, 1 otherwise.
# ALab: Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.

import os
import subprocess
import sys
import time

import IECore

import Gaffer
import GafferScene
import GafferUI

from Qt import QtCore, QtWidgets

OUT = os.environ.get( "BICYCLES_UI_TEST_OUT", "" )
MAX_STALL = float( os.environ.get( "BICYCLES_UI_MAX_STALL", "60" ) )

class _Test( object ) :

	def __init__( self, script ) :

		self.script = script
		self.render = script["InteractiveRender"]
		self.started = time.time()
		self.lastBeat = time.time()
		self.maxStall = 0.0
		self.failures = []
		self.log = open( os.path.join( OUT, "ui_test.log" ), "w" )
		self.heartbeat = QtCore.QTimer()
		self.heartbeat.timeout.connect( self.__beat )
		self.heartbeat.start( 100 )
		self.steps = []
		self.waiting = None

	def say( self, text ) :

		line = "%7.1f s  %s" % ( time.time() - self.started, text )
		self.log.write( line + "\n" )
		self.log.flush()
		sys.stderr.write( "UI test : " + line + "\n" )

	def check( self, condition, text ) :

		self.say( ( "ok   " if condition else "FAIL " ) + text )
		if not condition :
			self.failures.append( text )

	def __beat( self ) :

		now = time.time()
		stall = now - self.lastBeat - 0.1
		if stall > self.maxStall :
			self.maxStall = stall
		if stall > 2.0 :
			self.say( "the UI did not answer for %.1f s" % stall )
		self.lastBeat = now

	# Steps : each is a function run on the UI thread, then a wait (seconds,
	# or a condition with a timeout) before the next.

	def run( self, steps ) :

		self.steps = list( steps )
		QtCore.QTimer.singleShot( 0, self.__next )

	def __next( self ) :

		if not self.steps :
			self.finish()
			return
		action, wait = self.steps.pop( 0 )
		try :
			action()
		except Exception as e :
			self.check( False, "%s raised %s" % ( getattr( action, "__name__", action ), e ) )
			self.finish()
			return
		if isinstance( wait, ( int, float ) ) :
			QtCore.QTimer.singleShot( int( wait * 1000 ), self.__next )
		else :
			condition, timeout, text = wait
			self.waiting = ( condition, time.time() + timeout, text )
			QtCore.QTimer.singleShot( 200, self.__poll )

	def __poll( self ) :

		condition, deadline, text = self.waiting
		try :
			ok = condition()
		except Exception as e :
			ok = False
		if ok :
			self.check( True, text )
			QtCore.QTimer.singleShot( 0, self.__next )
		elif time.time() > deadline :
			self.check( False, text + " (timed out)" )
			self.finish()
		else :
			QtCore.QTimer.singleShot( 500, self.__poll )

	def finish( self ) :

		self.heartbeat.stop()
		self.check( self.maxStall <= MAX_STALL, "the UI answered within %.0f s all along (longest stall %.1f s)" % ( MAX_STALL, self.maxStall ) )
		try :
			self.render["state"].setValue( GafferScene.InteractiveRender.State.Stopped )
		except Exception :
			pass
		self.say( "PASSED" if not self.failures else "FAILED : " + "; ".join( self.failures ) )
		self.log.close()
		code = 0 if not self.failures else 1
		# Gaffer's own exit can wait on its background tasks : leave at once,
		# the result being written.
		sys.stdout.flush()
		sys.stderr.flush()
		os._exit( code )

	# Helpers for the steps.

	def screenshot( self, name ) :

		path = os.path.join( OUT, name )
		result = subprocess.run( [ "import", "-window", "root", path ], stdout = subprocess.PIPE, stderr = subprocess.STDOUT )
		self.check( result.returncode == 0 and os.path.exists( path ), "screenshot " + path )

	def messages( self, level = IECore.Msg.Level.Warning ) :

		m = self.render["messages"].getValue().value
		return [ m[i].message for i in range( m.size() ) if m[i].level <= level ]

	def furStrands( self ) :

		catalogue = self.script["Catalogue"]
		metadata = catalogue["out"].metadata()
		return metadata.get( "bicycles:fur:/fur:strands", IECore.StringData( "" ) ).value

_tests = []

def __start( script ) :

	if "InteractiveRender" not in script or "Fur" not in script :
		return False
	test = _Test( script )
	# Qt holds the test's timers' callbacks weakly : the test lives here.
	_tests.append( test )
	State = GafferScene.InteractiveRender.State
	render = test.render
	groom = script["Fur"]["parameters"]["groom"]["value"]
	move = script["MoveStoat"]["transform"]["translate"]["x"] if "MoveStoat" in script else None

	nodeEditor = []
	def openNodeEditor() :
		# The InteractiveRender's Node Editor, where its log shows.
		window = GafferUI.ScriptWindow.acquire( script )
		nodeEditor.append( GafferUI.NodeEditor.acquire( render, floating = True ) )
		w = nodeEditor[0].ancestor( GafferUI.Window )
		if w is not None :
			w._qtWidget().resize( 560, 760 )
			w._qtWidget().move( 1300, 40 )
		window._qtWidget().resize( 1280, 1000 )
		window._qtWidget().move( 0, 0 )
		test.say( "Node Editor open on InteractiveRender" )

	def setState( state, text ) :
		def f() :
			render["state"].setValue( state )
			test.say( text )
		f.__name__ = text
		return f

	def moveStoat( x ) :
		def f() :
			if move is not None :
				move.setValue( x )
				test.say( "stoat moved to x = %g" % x )
		f.__name__ = "move"
		return f

	# An empty groom : Bicycles renders the stoat without fur and warns
	# ("the groom has no strands"), as stock Cycles warns about missing data.
	# The fur pointed at another of the stoat's meshes instead stops the
	# render with an error (the groom's rest skin is not that mesh), which
	# the messages show as any Cycles error.
	groomPath = groom.getValue()
	def emptyGroom() :
		from GafferBicyclesTest.FurTest import writeGroom
		path = writeGroom( os.path.join( OUT, "empty.bfur" ), numStrands = 0 )
		groom.setValue( str( path ) )
		test.say( "the fur's groom set to an empty groom" )

	def groomBack() :
		groom.setValue( groomPath )
		test.say( "the fur's groom set back to %s" % groomPath )

	# A render finished since `mark()` : Bicycles' last status ("Rendering
	# Done" in an interactive render, "Finished" in a batch one) among the
	# InteractiveRender's Info messages since then.
	marked = [ 0 ]
	def mark() :
		marked[0] = len( test.messages( IECore.Msg.Level.Info ) )
	def finished() :
		messages = test.messages( IECore.Msg.Level.Info )
		# Starting the render clears its messages.
		start = marked[0] if len( messages ) >= marked[0] else 0
		# Bicycles says "Rendering Done" again at pauses and edits : only a
		# Done after a first sample of a render since then counts.
		since = messages[start:]
		first = next( ( i for i, m in enumerate( since ) if "| Sample 1/" in m ), None )
		return first is not None and any( m.endswith( "| Finished" ) or "| Rendering Done" in m for m in since[first:] )

	# The Node Editor's log showing warnings and errors only, or everything.
	def logLevel( level ) :
		def f() :
			widget = nodeEditor[0].nodeUI().plugValueWidget( render["messages"] )
			widget.messageWidget().setMessageLevel( level )
			test.say( "the log shows %s and up" % IECore.Msg.levelAsString( level ) )
		f.__name__ = "logLevel"
		return f

	madeAt = [ 0 ]
	def countWarnings() :
		madeAt[0] = len( test.messages() )

	def furWarningShown() :
		return any( "the groom has no strands, rendering without fur" in m for m in test.messages()[madeAt[0]:] )

	steps = [ ( openNodeEditor, 2 ) ]
	# Started, paused, moved, stopped while the fur is being made : the ALab
	# fur takes many seconds to make, so each cycle lands inside it.
	for cycle, ( first, second ) in enumerate( ( ( 3, 1 ), ( 6, 0.5 ), ( 10, 2 ), ( 1, 0.2 ) ) ) :
		steps += [
			( setState( State.Running, "cycle %d : started" % cycle ), first ),
			( setState( State.Paused, "cycle %d : paused" % cycle ), second ),
			( setState( State.Running, "cycle %d : started again" % cycle ), 1 ),
			( moveStoat( 0.02 * ( cycle + 1 ) ), second ),
			( setState( State.Stopped, "cycle %d : stopped" % cycle ), 1 ),
		]
	steps += [
		( moveStoat( 0 ), 0.5 ),
		( mark, 0 ),
		( setState( State.Running, "started for the picture" ), ( lambda : finished() and test.furStrands() not in ( "", "0" ), 1800, "the render finished, the Catalogue showing the stoat with its fur" ) ),
		( lambda : test.say( "fur strands : %s" % test.furStrands() ), 3 ),
		( lambda : test.screenshot( "gaffer_ui_alab_fur.png" ), 1 ),
		( countWarnings, 0 ),
		( mark, 0 ),
		( emptyGroom, ( furWarningShown, 900, "Bicycles' warning shows in the InteractiveRender's messages" ) ),
		( lambda : None, ( lambda : test.furStrands() == "0", 600, "the Catalogue shows the stoat without fur" ) ),
		( lambda : test.say( "messages : " + " | ".join( test.messages()[madeAt[0]:] ) ), 0 ),
		( lambda : None, ( finished, 1800, "the render without fur finished" ) ),
		( logLevel( IECore.Msg.Level.Warning ), 1 ),
		( lambda : test.screenshot( "gaffer_ui_alab_fur_warning.png" ), 1 ),
		( logLevel( IECore.Msg.Level.Info ), 0.5 ),
		( mark, 0 ),
		( groomBack, ( lambda : finished() and test.furStrands() not in ( "", "0" ), 1800, "the fur is back, rendered to the end" ) ),
		( lambda : test.screenshot( "gaffer_ui_alab_fur_back.png" ), 1 ),
		( setState( State.Stopped, "stopped" ), 1 ),
	]
	test.run( steps )
	return False

def __scriptAdded( container, script ) :

	GafferUI.EventLoop.addIdleCallback( lambda : __start( script ) )

if OUT :
	application.root()["scripts"].childAddedSignal().connect( __scriptAdded )
