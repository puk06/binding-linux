cmake_minimum_required(VERSION 3.16)
project(binding_linux_layer C)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS ON)

find_path(OPENXR_INCLUDE_DIR
    NAMES openxr/openxr.h
    PATHS /usr/include /usr/local/include
    REQUIRED
)

add_library(binding_linux_layer SHARED
    src/layer.c
)

target_include_directories(binding_linux_layer PRIVATE
    ${OPENXR_INCLUDE_DIR}
)

target_compile_options(binding_linux_layer PRIVATE
    -Wall
    -Wextra
    -Wno-unused-parameter
    -O2
    -fvisibility=hidden
)

target_link_libraries(binding_linux_layer PRIVATE
    pthread
)

set_target_properties(binding_linux_layer PROPERTIES
    PREFIX ""
    OUTPUT_NAME "libbinding_linux_layer"
)

configure_file(
    ${CMAKE_CURRENT_SOURCE_DIR}/manifest.json
    ${CMAKE_CURRENT_BINARY_DIR}/binding_linux.json
    COPYONLY
)

install(TARGETS binding_linux_layer
    LIBRARY DESTINATION lib
)
install(FILES ${CMAKE_CURRENT_SOURCE_DIR}/manifest.json
    DESTINATION share/openxr/1/api_layers/implicit.d
    RENAME binding_linux.json
)
