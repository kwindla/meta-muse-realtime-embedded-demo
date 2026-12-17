cmake_minimum_required(VERSION 3.22)
include($ENV{IDF_PATH}/tools/cmake/project.cmake)
idf_build_set_property(MINIMAL_BUILD ON)
project(muse-echoear)

execute_process(COMMAND "${PYTHON}" "${CMAKE_CURRENT_SOURCE_DIR}/scripts/check-sdkconfig.py"
    --validate-only "${SDKCONFIG}" RESULT_VARIABLE playback_config_invalid)
if(playback_config_invalid)
    message(FATAL_ERROR "Invalid playback loudness configuration")
endif()

include(cmake/peer_pem_psram.cmake)

include(cmake/display_http_psram.cmake)
include(cmake/display_littlefs_guard.cmake)
include(cmake/echoear_aec_memory.cmake)
